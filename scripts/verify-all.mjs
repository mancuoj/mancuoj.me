#!/usr/bin/env node
import { execSync, spawnSync } from 'node:child_process'

function ghToken() {
  try {
    return execSync('gh auth token', { stdio: ['ignore', 'pipe', 'ignore'] })
      .toString()
      .trim()
  } catch {
    return ''
  }
}

const token = process.env.GITHUB_TOKEN || process.env.GH_TOKEN || ghToken()
const env = { ...process.env }
if (token) {
  env.GITHUB_TOKEN = token
} else if (env.OFFLINE !== '1') {
  console.warn('[verify-all] 未检测到 GITHUB_TOKEN/gh 登录态，本地将按离线兜底尝试构建')
}

const build = spawnSync('pnpm', ['build'], { stdio: 'inherit', env })
if (build.status !== 0) process.exit(build.status ?? 1)

const verifyDist = spawnSync('node', ['scripts/verify-dist.mjs'], { stdio: 'inherit', env })
process.exit(verifyDist.status ?? 1)
