import { useEffect } from 'react'
import { useRouter } from 'next/router'

export default function AwsFleetRedirectPage() {
  const router = useRouter()
  useEffect(() => {
    void router.replace('/devices?tab=aws')
  }, [router])
  return null
}
