import { useEffect } from 'react'
import { useRouter } from 'next/router'

export default function HomeRedirect() {
  const router = useRouter()
  useEffect(() => {
    fetch('/api/auth/me')
      .then((r) => router.replace(r.ok ? '/dashboard' : '/login'))
      .catch(() => router.replace('/login'))
  }, [router])
  return <div className="session-loading">Redirecting…</div>
}
