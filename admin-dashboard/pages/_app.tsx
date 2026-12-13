import React from 'react'
import type { AppProps } from 'next/app'
import '../styles/globals.css'
import { AdminProvider } from '../lib/adminContext'

export default function App({ Component, pageProps }: AppProps) {
  return (
    <AdminProvider>
      <Component {...pageProps} />
    </AdminProvider>
  )
}
