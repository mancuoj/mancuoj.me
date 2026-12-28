import { defineConfig } from 'cf/config'

export default defineConfig({
  worker: {
    name: 'mancuoj-me',
    compatibilityDate: '2026-10-30',
    assets: {
      htmlHandling: 'auto-trailing-slash',
      notFoundHandling: '404-page',
    },
    domains: ['mancuoj.me', 'www.mancuoj.me'],
  },
})
