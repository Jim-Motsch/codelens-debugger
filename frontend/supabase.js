import { createClient } from '@supabase/supabase-js'

const supabaseUrl = 'https://psookuogjmqlvaoutdtx.supabase.co'
const supabaseKey = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InBzb29rdW9nam1xbHZhb3V0ZHR4Iiwicm9sZSI6ImFub24iLCJpYXQiOjE3NzU4NTUxNDksImV4cCI6MjA5MTQzMTE0OX0.JOcWwyhPxKNzGKlgaUB1mU6Lc6vSHkgr_g6w54Et8OI'

export const supabase = createClient(supabaseUrl, supabaseKey)

// Returns headers carrying the signed-in user's access token, which the
// backend verifies before running paid features like AI chat.
export async function authHeaders() {
  const { data: { session } } = await supabase.auth.getSession()
  const headers = { 'Content-Type': 'application/json' }
  if (session?.access_token) headers.Authorization = `Bearer ${session.access_token}`
  return headers
}

export async function checkSubscription() {
  try {
    const res = await fetch('https://codelens-debugger.onrender.com/api/check-subscription', {
      method: 'POST',
      headers: await authHeaders(),
      body: JSON.stringify({})
    })
    if (!res.ok) return false
    const data = await res.json()
    return data.pro
  } catch (e) {
    return false
  }
}
