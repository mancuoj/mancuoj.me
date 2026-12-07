import { defineConfig } from 'astro/config'
import siteConfig from './config.json' with { type: 'json' }

export default defineConfig({
  site: siteConfig.homeUrl,
  build: { format: 'file', inlineStylesheets: 'always' },
})
