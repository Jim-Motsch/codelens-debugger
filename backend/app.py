from dotenv import load_dotenv
load_dotenv()
import os

"""
CodeLens Debugger — Flask Backend
==================================
Analyzes code for bugs, style issues, and potential errors.
Supports: Python, JavaScript, Java, C++

Analysis methods:
  - AST parsing (Python)
  - Pattern-based detection (all languages)
  - Common bug pattern matching
  - AI-powered deep analysis + chat (Anthropic API)
"""

from flask import Flask, request, jsonify, g
from flask_cors import CORS
import ast
import re
import traceback
import json
import hmac
import hashlib
from datetime import datetime, timezone
from functools import wraps
import anthropic

app = Flask(__name__)

# Restrict browser origins if ALLOWED_ORIGINS is set (comma-separated),
# e.g. "https://codelens.vercel.app". CORS only limits browsers, so the
# real protection for paid endpoints is the auth check below.
_allowed_origins = [o.strip() for o in os.environ.get('ALLOWED_ORIGINS', '').split(',') if o.strip()]
CORS(app, origins=_allowed_origins or '*')

# Usage limits for the AI chat (per user, per UTC day)
FREE_CHAT_LIMIT = int(os.environ.get('FREE_CHAT_LIMIT', '3'))
PRO_CHAT_LIMIT = int(os.environ.get('PRO_CHAT_LIMIT', '200'))

# Request size limits for the AI chat, so one request can't burn lots of tokens
MAX_CODE_CHARS = 20000
MAX_MESSAGE_CHARS = 4000
MAX_HISTORY_MESSAGES = 20

# Anthropic client
ai_client = anthropic.Anthropic()

# In-memory storage for analysis history
analysis_history = []


# ============================================================================
# Language Detection
# ============================================================================

def detect_language(code):
    """Auto-detect programming language from code content."""
    code_lower = code.strip().lower()

    if any(kw in code for kw in ['def ', 'import ', 'print(', 'elif ', 'self.', '__init__']):
        return 'python'
    if any(kw in code for kw in ['public static void', 'System.out', 'public class', 'private ', 'String[]']):
        return 'java'
    if any(kw in code for kw in ['#include', 'cout', 'cin', 'std::', 'nullptr', '->', 'int main()']):
        return 'cpp'
    if any(kw in code for kw in ['const ', 'let ', 'var ', '=>', 'console.log', 'function ', 'document.']):
        return 'javascript'

    return 'python'


# ============================================================================
# Python Analyzer (AST-based)
# ============================================================================

class PythonAnalyzer:
    def __init__(self, code):
        self.code = code
        self.lines = code.split('\n')
        self.issues = []

    def analyze(self):
        self._check_syntax()
        self._check_common_bugs()
        self._check_style()
        self._check_best_practices()
        return self.issues

    def _add_issue(self, severity, line, message, suggestion, category="bug"):
        self.issues.append({
            'severity': severity,
            'line': line,
            'message': message,
            'suggestion': suggestion,
            'category': category,
        })

    def _check_syntax(self):
        try:
            tree = ast.parse(self.code)
            self._analyze_ast(tree)
        except SyntaxError as e:
            self._add_issue(
                'error', e.lineno or 1,
                f"Syntax Error: {e.msg}",
                f"Fix the syntax at line {e.lineno}: check for missing colons, brackets, or indentation.",
                "syntax"
            )

    def _analyze_ast(self, tree):
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                self._add_issue(
                    'warning', node.lineno,
                    "Bare 'except:' catches all exceptions including KeyboardInterrupt and SystemExit.",
                    "Specify the exception type: except ValueError: or except Exception:",
                    "best_practice"
                )

            if isinstance(node, ast.FunctionDef):
                for default in node.args.defaults:
                    if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                        self._add_issue(
                            'warning', node.lineno,
                            f"Mutable default argument in function '{node.name}'. This is shared across all calls.",
                            "Use None as default and create the mutable object inside the function: def f(x=None): x = x or []",
                            "bug"
                        )

                assigned = set()
                used = set()
                for child in ast.walk(node):
                    if isinstance(child, ast.Assign):
                        for target in child.targets:
                            if isinstance(target, ast.Name):
                                assigned.add(target.id)
                    if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                        used.add(child.id)

                unused = assigned - used - {'_', 'self'}
                for var in unused:
                    self._add_issue(
                        'info', node.lineno,
                        f"Variable '{var}' is assigned but never used in function '{node.name}'.",
                        f"Remove the unused variable or use it in your logic.",
                        "style"
                    )

            if isinstance(node, ast.Compare):
                for op, comparator in zip(node.ops, node.comparators):
                    if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(comparator, ast.Constant) and comparator.value is None:
                        self._add_issue(
                            'warning', node.lineno,
                            "Comparison to None should use 'is' or 'is not', not '==' or '!='.",
                            "Replace '== None' with 'is None' or '!= None' with 'is not None'.",
                            "style"
                        )

            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'type':
                self._add_issue(
                    'info', node.lineno,
                    "Using type() for type checking. isinstance() is usually preferred.",
                    "Use isinstance(obj, ClassName) instead of type(obj) == ClassName.",
                    "best_practice"
                )

    def _check_common_bugs(self):
        for i, line in enumerate(self.lines, 1):
            stripped = line.strip()

            if re.search(r'/\s*0\b', stripped) and not stripped.startswith('#'):
                self._add_issue('error', i,
                    "Potential division by zero.",
                    "Add a check before dividing: if divisor != 0: result = x / divisor",
                    "bug")

            match = re.search(r'\bis\s+(\d+)', stripped)
            if match and not stripped.startswith('#'):
                self._add_issue('warning', i,
                    f"Using 'is' to compare with integer {match.group(1)}. 'is' checks identity, not equality.",
                    "Use '==' for value comparison. 'is' only works reliably for None, True, False.",
                    "bug")

            if stripped == 'while True:':
                has_break = any('break' in self.lines[j] for j in range(i, min(i + 20, len(self.lines))))
                if not has_break:
                    self._add_issue('warning', i,
                        "while True loop without a visible break statement — potential infinite loop.",
                        "Add a break condition or use a bounded loop like 'while condition:'",
                        "bug")

            if re.search(r'\+\s*=.*["\']', stripped) and any('for ' in self.lines[j] for j in range(max(0, i-5), i)):
                self._add_issue('info', i,
                    "String concatenation with += in a loop is inefficient in Python.",
                    "Use a list and ''.join() for better performance: parts.append(s); result = ''.join(parts)",
                    "performance")

            if stripped.startswith('global '):
                self._add_issue('info', i,
                    "Using global variables can make code harder to test and debug.",
                    "Consider passing values as function parameters or using a class instead.",
                    "best_practice")

    def _check_style(self):
        for i, line in enumerate(self.lines, 1):
            if len(line) > 120:
                self._add_issue('info', i,
                    f"Line is {len(line)} characters long (PEP 8 recommends max 79-120).",
                    "Break the line into multiple lines for readability.",
                    "style")

            if line != line.rstrip() and line.strip():
                self._add_issue('info', i,
                    "Trailing whitespace detected.",
                    "Remove trailing spaces at the end of the line.",
                    "style")

            if '\t' in line and '    ' in line:
                self._add_issue('warning', i,
                    "Mixed tabs and spaces for indentation.",
                    "Use consistent indentation — PEP 8 recommends 4 spaces.",
                    "style")

    def _check_best_practices(self):
        full_code = self.code

        if 'def ' in full_code:
            for i, line in enumerate(self.lines, 1):
                if re.match(r'\s+print\(', line) and not line.strip().startswith('#'):
                    if any(kw in line.lower() for kw in ['debug', 'test', 'here', 'xxx', 'todo']):
                        self._add_issue('info', i,
                            "Debug print statement found. Consider using logging instead.",
                            "import logging; logging.debug() for debug output that can be toggled.",
                            "best_practice")

        try:
            tree = ast.parse(self.code)
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef):
                    if not (node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)):
                        if len(node.body) > 3:
                            self._add_issue('info', node.lineno,
                                f"Function '{node.name}' has no docstring.",
                                f"Add a docstring: def {node.name}(...):\n    \"\"\"Description of what this function does.\"\"\"",
                                "best_practice")
        except SyntaxError:
            pass


# ============================================================================
# JavaScript Analyzer
# ============================================================================

class JavaScriptAnalyzer:
    def __init__(self, code):
        self.code = code
        self.lines = code.split('\n')
        self.issues = []

    def analyze(self):
        self._check_common_bugs()
        self._check_style()
        return self.issues

    def _add_issue(self, severity, line, message, suggestion, category="bug"):
        self.issues.append({
            'severity': severity,
            'line': line,
            'message': message,
            'suggestion': suggestion,
            'category': category,
        })

    def _check_common_bugs(self):
        for i, line in enumerate(self.lines, 1):
            stripped = line.strip()

            if re.match(r'\bvar\s+', stripped):
                self._add_issue('warning', i,
                    "'var' has function-scoping issues and is hoisted unexpectedly.",
                    "Use 'let' for variables that change, or 'const' for constants.",
                    "best_practice")

            if re.search(r'[^=!]==[^=]', stripped) and not stripped.startswith('//'):
                self._add_issue('warning', i,
                    "Using '==' (loose equality) which performs type coercion.",
                    "Use '===' (strict equality) to avoid unexpected type coercion bugs.",
                    "bug")

            if re.search(r'!=[^=]', stripped) and not stripped.startswith('//'):
                self._add_issue('warning', i,
                    "Using '!=' (loose inequality) which performs type coercion.",
                    "Use '!==' (strict inequality) for safer comparisons.",
                    "bug")

            if stripped and not stripped.startswith('//') and not stripped.startswith('/*'):
                if stripped.endswith(')') or (re.match(r'^(let|const|var|return)\s', stripped) and not stripped.endswith(';') and not stripped.endswith('{')):
                    if not any(stripped.endswith(c) for c in ['{', '}', '(', ',', '=>']):
                        self._add_issue('info', i,
                            "Possible missing semicolon.",
                            "Add a semicolon at the end of the statement for consistency.",
                            "style")

            if 'console.log' in stripped and not stripped.startswith('//'):
                self._add_issue('info', i,
                    "console.log() found — remember to remove debug logging before production.",
                    "Use a proper logging library or remove before deploying.",
                    "best_practice")

            indent = len(line) - len(line.lstrip())
            if indent > 24 and ('=>' in stripped or 'function' in stripped):
                self._add_issue('info', i,
                    "Deeply nested callbacks detected (callback hell).",
                    "Consider using async/await or Promise.all() for cleaner async code.",
                    "best_practice")

            if re.search(r'/\s*0\b', stripped) and not stripped.startswith('//'):
                self._add_issue('error', i,
                    "Potential division by zero.",
                    "Add a check: if (divisor !== 0) { result = x / divisor; }",
                    "bug")

    def _check_style(self):
        for i, line in enumerate(self.lines, 1):
            if len(line) > 120:
                self._add_issue('info', i,
                    f"Line is {len(line)} characters long.",
                    "Break into multiple lines for readability.", "style")


# ============================================================================
# Java Analyzer
# ============================================================================

class JavaAnalyzer:
    def __init__(self, code):
        self.code = code
        self.lines = code.split('\n')
        self.issues = []

    def analyze(self):
        self._check_common_bugs()
        self._check_style()
        return self.issues

    def _add_issue(self, severity, line, message, suggestion, category="bug"):
        self.issues.append({
            'severity': severity, 'line': line,
            'message': message, 'suggestion': suggestion, 'category': category,
        })

    def _check_common_bugs(self):
        for i, line in enumerate(self.lines, 1):
            stripped = line.strip()

            if re.search(r'==\s*"', stripped) and 'String' in self.code:
                self._add_issue('error', i,
                    "Comparing strings with '==' checks reference equality, not content.",
                    "Use .equals() for string comparison: str1.equals(str2)",
                    "bug")

            if re.search(r'\.length\b|\.size\(\)|\.get\(', stripped):
                prev_lines = '\n'.join(self.lines[max(0,i-3):i-1])
                if 'null' not in prev_lines and 'if' not in prev_lines:
                    self._add_issue('warning', i,
                        "Potential NullPointerException — method called without null check.",
                        "Add a null check: if (obj != null) { obj.method(); }",
                        "bug")

            if stripped == 'catch' or re.search(r'catch\s*\([^)]*\)\s*\{\s*\}', stripped):
                self._add_issue('warning', i,
                    "Empty catch block silently swallows exceptions.",
                    "Log the exception or handle it: catch (Exception e) { e.printStackTrace(); }",
                    "bug")

            if 'System.out.print' in stripped:
                self._add_issue('info', i,
                    "System.out.println() used — consider using a logging framework.",
                    "Use java.util.logging or SLF4J for configurable logging.",
                    "best_practice")

            if re.search(r'\bArrayList\s*[^<]|List\s+\w+\s*=\s*new\s+ArrayList\s*\(\)', stripped):
                self._add_issue('warning', i,
                    "Raw type used without generics — loses type safety.",
                    "Use generics: ArrayList<String> list = new ArrayList<>();",
                    "best_practice")

            if re.search(r'new\s+(Scanner|BufferedReader|FileReader|FileWriter|Connection)', stripped):
                has_try = any('try' in self.lines[j] for j in range(max(0, i-3), i))
                if not has_try:
                    self._add_issue('warning', i,
                        "Resource opened without try-with-resources — potential resource leak.",
                        "Use try-with-resources: try (Scanner sc = new Scanner(file)) { ... }",
                        "bug")

    def _check_style(self):
        for i, line in enumerate(self.lines, 1):
            stripped = line.strip()
            if len(line) > 120:
                self._add_issue('info', i,
                    f"Line is {len(line)} characters long.", "Break into multiple lines.", "style")

            match = re.match(r'(public\s+)?class\s+([a-z]\w*)', stripped)
            if match:
                self._add_issue('warning', i,
                    f"Class name '{match.group(2)}' should start with an uppercase letter.",
                    f"Rename to '{match.group(2).capitalize()}' following Java naming conventions.",
                    "style")


# ============================================================================
# C++ Analyzer
# ============================================================================

class CppAnalyzer:
    def __init__(self, code):
        self.code = code
        self.lines = code.split('\n')
        self.issues = []

    def analyze(self):
        self._check_common_bugs()
        self._check_style()
        return self.issues

    def _add_issue(self, severity, line, message, suggestion, category="bug"):
        self.issues.append({
            'severity': severity, 'line': line,
            'message': message, 'suggestion': suggestion, 'category': category,
        })

    def _check_common_bugs(self):
        for i, line in enumerate(self.lines, 1):
            stripped = line.strip()

            if re.search(r'\[\s*\w+\s*\]', stripped) and not stripped.startswith('//'):
                if 'for' in '\n'.join(self.lines[max(0,i-3):i]):
                    self._add_issue('info', i,
                        "Array access in a loop — ensure bounds checking.",
                        "Use .at() for bounds-checked access or verify index < size.",
                        "bug")

            if re.search(r'\bnew\s+\w+', stripped) and not stripped.startswith('//'):
                self._add_issue('warning', i,
                    "Dynamic allocation with 'new' — ensure matching delete or use smart pointers.",
                    "Use std::unique_ptr or std::shared_ptr instead of raw new/delete.",
                    "bug")

            if stripped == 'using namespace std;':
                self._add_issue('warning', i,
                    "'using namespace std;' can cause name collisions in larger projects.",
                    "Use specific imports: using std::cout; using std::string; or prefix with std::",
                    "best_practice")

            match = re.match(r'\s*(int|float|double|char|bool)\s+(\w+)\s*;', stripped)
            if match and '=' not in stripped:
                self._add_issue('warning', i,
                    f"Variable '{match.group(2)}' declared without initialization — undefined behavior if read.",
                    f"Initialize on declaration: {match.group(1)} {match.group(2)} = 0;",
                    "bug")

            if re.search(r'/\s*0\b', stripped) and not stripped.startswith('//'):
                self._add_issue('error', i,
                    "Potential division by zero — undefined behavior in C++.",
                    "Add a zero check before dividing.",
                    "bug")

            if 'gets(' in stripped:
                self._add_issue('error', i,
                    "gets() is vulnerable to buffer overflow and was removed in C++14.",
                    "Use std::getline(std::cin, str) or fgets() instead.",
                    "security")

            if re.search(r'[=<>]\s*\d{2,}', stripped) and not stripped.startswith('//') and '#define' not in stripped:
                self._add_issue('info', i,
                    "Magic number detected — unnamed numeric constants reduce readability.",
                    "Define as a named constant: const int MAX_SIZE = 100;",
                    "style")

    def _check_style(self):
        for i, line in enumerate(self.lines, 1):
            if len(line) > 120:
                self._add_issue('info', i,
                    f"Line is {len(line)} characters long.", "Keep lines under 120 characters.", "style")


# ============================================================================
# Main Analysis Function
# ============================================================================

def analyze_code(code, language=None):
    """Run static analysis on the provided code."""
    if not language:
        language = detect_language(code)

    analyzers = {
        'python': PythonAnalyzer,
        'javascript': JavaScriptAnalyzer,
        'java': JavaAnalyzer,
        'cpp': CppAnalyzer,
    }

    analyzer_class = analyzers.get(language, PythonAnalyzer)
    analyzer = analyzer_class(code)
    issues = analyzer.analyze()

    severity_order = {'error': 0, 'warning': 1, 'info': 2}
    issues.sort(key=lambda x: (severity_order.get(x['severity'], 3), x['line']))

    summary = {
        'total_issues': len(issues),
        'errors': sum(1 for i in issues if i['severity'] == 'error'),
        'warnings': sum(1 for i in issues if i['severity'] == 'warning'),
        'info': sum(1 for i in issues if i['severity'] == 'info'),
        'language': language,
        'lines_of_code': len([l for l in code.split('\n') if l.strip()]),
    }

    return {'issues': issues, 'summary': summary}


# ============================================================================
# Supabase auth + usage limits
# ============================================================================

_supabase_client = None


def get_supabase():
    """Return a Supabase client using the service role key (server only)."""
    global _supabase_client
    if _supabase_client is None:
        from supabase import create_client
        url = os.environ.get('SUPABASE_URL')
        key = os.environ.get('SUPABASE_SERVICE_KEY')
        if not url or not key:
            raise RuntimeError('SUPABASE_URL and SUPABASE_SERVICE_KEY must be set')
        _supabase_client = create_client(url, key)
    return _supabase_client


def get_verified_user():
    """Validate the Supabase access token from the Authorization header.

    Supabase checks the JWT signature and expiry, so a forged or expired
    token is rejected. Returns the user object, or None.
    """
    auth_header = request.headers.get('Authorization', '')
    if not auth_header.startswith('Bearer '):
        return None
    token = auth_header[len('Bearer '):].strip()
    if not token:
        return None
    try:
        res = get_supabase().auth.get_user(token)
        return res.user if res and res.user else None
    except Exception:
        return None


def require_user(f):
    """Route decorator: reject requests without a valid Supabase session."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        user = get_verified_user()
        if user is None:
            return jsonify({'error': 'Authentication required'}), 401
        g.user = user
        return f(*args, **kwargs)
    return wrapper


def is_pro(email):
    if not email:
        return False
    result = (get_supabase().table('subscriptions')
              .select('status').eq('email', email).eq('status', 'active').execute())
    return len(result.data) > 0


def consume_chat_credit(user_id, limit):
    """Atomically count one chat message for today.

    Returns the new count for today, or None if the user is already at the
    limit. Uses the increment_chat_usage SQL function (see
    backend/supabase/chat_usage.sql) so parallel requests can't exceed it.
    """
    today = datetime.now(timezone.utc).date().isoformat()
    res = get_supabase().rpc('increment_chat_usage', {
        'p_user_id': user_id, 'p_day': today, 'p_limit': limit,
    }).execute()
    count = res.data
    if isinstance(count, list):
        count = count[0] if count else None
    if count is None or count < 0:
        return None
    return count


def release_chat_credit(user_id):
    """Give a credit back when the AI call itself failed."""
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        get_supabase().rpc('decrement_chat_usage', {
            'p_user_id': user_id, 'p_day': today,
        }).execute()
    except Exception as e:
        print(f"Usage refund error: {e}")


def clean_history(history):
    """Keep only well-formed user/assistant text turns, most recent first."""
    if not isinstance(history, list):
        return []
    cleaned = []
    for m in history[-MAX_HISTORY_MESSAGES:]:
        if (isinstance(m, dict) and m.get('role') in ('user', 'assistant')
                and isinstance(m.get('content'), str) and m['content'].strip()):
            cleaned.append({'role': m['role'], 'content': m['content'][:MAX_MESSAGE_CHARS]})
    # The API requires the first message to be from the user
    while cleaned and cleaned[0]['role'] != 'user':
        cleaned.pop(0)
    return cleaned


# ============================================================================
# AI Chat Helper
# ============================================================================

def build_system_prompt(code, language, issues):
    """Build the system prompt with full code context for the AI."""
    issues_summary = ""
    if issues:
        issues_summary = "\n".join([
            f"- Line {i['line']} [{i['severity'].upper()}] {i['message']}"
            for i in issues[:20]  # cap at 20 to avoid token bloat
        ])
    else:
        issues_summary = "No issues detected by static analysis."

    return f"""You are CodeLens AI, an expert code reviewer embedded in a debugging tool.

The user is working with the following {language} code:

```{language}
{code}
```

Static analysis already found these issues:
{issues_summary}

Your job:
- Answer the user's questions about their specific code
- Explain bugs clearly, as if talking to a developer who wants to understand, not just copy a fix
- If asked to fix code, provide the corrected version with a brief explanation of what changed and why
- Be concise and direct — no filler, no unnecessary disclaimers
- Reference specific line numbers when relevant
- You have full context of the code above, so never ask the user to paste it again"""


# ============================================================================
# API Routes
# ============================================================================

@app.route('/api/analyze', methods=['POST'])
def api_analyze():
    """Analyze code and return issues."""
    data = request.json
    if not data or not data.get('code'):
        return jsonify({'error': 'No code provided'}), 400

    code = data['code']
    language = data.get('language')

    result = analyze_code(code, language)

    analysis_history.append({
        'id': len(analysis_history) + 1,
        'code_preview': code[:100] + ('...' if len(code) > 100 else ''),
        'language': result['summary']['language'],
        'issues_count': result['summary']['total_issues'],
        'timestamp': datetime.now().isoformat(),
    })

    return jsonify(result)


@app.route('/api/chat', methods=['POST'])
@require_user
def api_chat():
    """
    AI chat endpoint. Requires a Supabase access token:
      Authorization: Bearer <access_token>

    Accepts:
      - code: the current code in the editor
      - language: detected/selected language
      - issues: list of static analysis issues already found
      - messages: conversation history [{ role, content }, ...]
      - message: the new user message

    Returns:
      - reply: AI response string
      - usage: token counts
      - chat: { used, limit, pro } for today
    """
    data = request.get_json(silent=True)
    if not data:
        return jsonify({'error': 'No data provided'}), 400

    code = data.get('code', '')
    language = data.get('language', 'python')
    issues = data.get('issues', [])
    history = clean_history(data.get('messages', []))
    user_message = (data.get('message') or '').strip()

    if not isinstance(code, str) or not isinstance(user_message, str):
        return jsonify({'error': 'Invalid request'}), 400
    if not user_message:
        return jsonify({'error': 'No message provided'}), 400
    if not code:
        return jsonify({'error': 'No code provided'}), 400
    if len(code) > MAX_CODE_CHARS:
        return jsonify({'error': f'Code is too long (max {MAX_CODE_CHARS} characters)'}), 413
    if len(user_message) > MAX_MESSAGE_CHARS:
        return jsonify({'error': f'Message is too long (max {MAX_MESSAGE_CHARS} characters)'}), 413
    if language not in ('python', 'javascript', 'java', 'cpp'):
        language = 'python'
    if not isinstance(issues, list):
        issues = []
    issues = [i for i in issues[:20] if isinstance(i, dict)
              and isinstance(i.get('line'), int) and isinstance(i.get('severity'), str)
              and isinstance(i.get('message'), str)]

    # Enforce the plan limit on the server
    user = g.user
    try:
        pro = is_pro(user.email)
        limit = PRO_CHAT_LIMIT if pro else FREE_CHAT_LIMIT
        used = consume_chat_credit(user.id, limit)
    except Exception as e:
        print(f"Usage check error: {e}")
        return jsonify({'error': 'Could not verify your plan. Please try again.'}), 503

    if used is None:
        return jsonify({
            'error': 'Daily chat limit reached',
            'limit_reached': True,
            'chat': {'used': limit, 'limit': limit, 'pro': pro},
        }), 429

    messages = history + [{"role": "user", "content": user_message}]

    try:
        response = ai_client.messages.create(
            model="claude-sonnet-4-20250514",
            max_tokens=1000,
            system=build_system_prompt(code, language, issues),
            messages=messages,
        )

        reply = response.content[0].text

        return jsonify({
            'reply': reply,
            'usage': {
                'input_tokens': response.usage.input_tokens,
                'output_tokens': response.usage.output_tokens,
            },
            'chat': {'used': used, 'limit': limit, 'pro': pro},
        })

    except anthropic.APIError as e:
        print(f"Anthropic API error: {e}")
        release_chat_credit(user.id)
        return jsonify({'error': 'AI service error. Please try again.'}), 502
    except Exception as e:
        print(f"Chat error: {e}")
        release_chat_credit(user.id)
        return jsonify({'error': 'Unexpected error. Please try again.'}), 500


@app.route('/api/chat/usage', methods=['GET'])
@require_user
def api_chat_usage():
    """Return today's chat usage for the signed-in user."""
    user = g.user
    try:
        pro = is_pro(user.email)
        today = datetime.now(timezone.utc).date().isoformat()
        res = (get_supabase().table('chat_usage').select('count')
               .eq('user_id', user.id).eq('day', today).execute())
        used = res.data[0]['count'] if res.data else 0
    except Exception as e:
        print(f"Usage lookup error: {e}")
        return jsonify({'error': 'Could not load usage'}), 503
    limit = PRO_CHAT_LIMIT if pro else FREE_CHAT_LIMIT
    return jsonify({'used': used, 'limit': limit, 'pro': pro})


@app.route('/api/history', methods=['GET'])
def api_history():
    return jsonify(list(reversed(analysis_history[-50:])))


@app.route('/api/languages', methods=['GET'])
def api_languages():
    return jsonify({
        'languages': [
            {'id': 'python', 'name': 'Python', 'icon': '🐍'},
            {'id': 'javascript', 'name': 'JavaScript', 'icon': '⚡'},
            {'id': 'java', 'name': 'Java', 'icon': '☕'},
            {'id': 'cpp', 'name': 'C++', 'icon': '⚙️'},
        ]
    })


@app.route('/api/health', methods=['GET'])
def health():
    return jsonify({'status': 'ok'})

@app.route('/api/webhook', methods=['POST'])
def webhook():
    """Handle Lemon Squeezy webhook for subscription events."""
    # Verify webhook signature
    secret = os.environ.get('LEMON_SQUEEZY_SECRET', '')
    if not secret:
        # Without a secret anyone could compute a valid signature
        print("LEMON_SQUEEZY_SECRET is not set; rejecting webhook")
        return jsonify({'error': 'Webhook not configured'}), 503
    signature = request.headers.get('X-Signature', '')

    raw_body = request.get_data()

    expected = hmac.new(
        secret.encode('utf-8'),
        raw_body,
        hashlib.sha256
    ).hexdigest()
    
    if not hmac.compare_digest(signature, expected):
        return jsonify({'error': 'Invalid signature'}), 401

    data = request.json
    if not data:
        return jsonify({'error': 'No data'}), 400

    event_name = data.get('meta', {}).get('event_name', '')
    attrs = data.get('data', {}).get('attributes', {})

    if event_name in ['subscription_created', 'subscription_updated']:
        email = attrs.get('user_email', '')
        status = attrs.get('status', '')
        lemon_id = str(data.get('data', {}).get('id', ''))

        if email and status == 'active':
            try:
                sb = get_supabase()
                existing = sb.table('subscriptions').select('id').eq('email', email).execute()
                if existing.data:
                    sb.table('subscriptions').update({'status': status, 'lemon_squeezy_id': lemon_id}).eq('email', email).execute()
                else:
                    sb.table('subscriptions').insert({'email': email, 'status': status, 'lemon_squeezy_id': lemon_id}).execute()
            except Exception as e:
                print(f"Supabase error: {e}")

    return jsonify({'success': True})


@app.route('/api/check-subscription', methods=['POST'])
@require_user
def check_subscription():
    """Report whether the signed-in user has an active Pro subscription.

    Uses the email from the verified token, not one sent in the body, so
    callers can't look up other people's subscription status.
    """
    try:
        return jsonify({'pro': is_pro(g.user.email)})
    except Exception as e:
        print(f"Subscription check error: {e}")
        return jsonify({'pro': False})


if __name__ == '__main__':
    app.run(debug=os.environ.get('FLASK_DEBUG') == '1', port=5000)
