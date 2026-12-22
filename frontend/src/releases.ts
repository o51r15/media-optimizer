const owner = 'Amazing-Earth'
export const author = `https://github.com/${owner}`
const project = `${owner}/media-optimizer`
export const repository = `https://github.com/${project}`
export const releases = `${repository}/releases`
export type UpdateStatus = {
  daily: boolean
  attempted_at?: number
  checked_at?: number
  error?: 'offline' | 'limited' | 'timeout' | 'unavailable' | 'invalid'
  release?: { tag_name: string; assets: { name: string; size: number; state: string }[] } | null
}

export type ReleaseResult = {
  message: string
  release?: string
  action?: 'Download on GitHub' | 'View release on GitHub'
}

// Installer versions use four numbers. Compare components so 0.1.7.10 follows 0.1.7.9.
function version(tag: unknown) {
  if (typeof tag !== 'string' || !/^v?\d{1,5}(?:\.\d{1,5}){2,3}$/i.test(tag)) return null
  const parts = tag.replace(/^v/i, '').split('.').map(Number)
  if (parts.length === 3) parts.push(0)
  return parts
}

export function compareRelease(current: string, data: unknown): ReleaseResult {
  const installed = version(current)
  if (!data || typeof data !== 'object' || !('tag_name' in data)) {
    return { message: 'GitHub returned an incomplete release. Check the releases page.' }
  }
  const tag = data.tag_name
  const published = version(tag)
  if (!installed || !published || typeof tag !== 'string' ||
      ('draft' in data && data.draft) || ('prerelease' in data && data.prerelease)) {
    return { message: 'Could not compare these versions. Check the releases page.' }
  }
  const number = tag.replace(/^v/i, '')
  const difference = published.map((part, i) => part - installed[i]).find(delta => delta !== 0)
  if (!difference) return { message: 'You have the latest GitHub release.' }
  if (difference < 0) return { message: `Your build is newer than the latest GitHub release (v${number}).` }

  const release = `${releases}/tag/${tag}`
  const name = `MediaOptimizer-${number}-setup.exe`
  // Always build links from our project address, never a URL supplied in the response.
  const found = 'assets' in data && Array.isArray(data.assets) &&
    data.assets.some(asset => asset?.name === name && asset.state === 'uploaded' && asset.size > 0)
  return {
    message: `Version ${number} is available.`,
    release,
    action: found ? 'Download on GitHub' : 'View release on GitHub',
  }
}

export function releaseStatus(current: string, status: UpdateStatus): ReleaseResult {
  if (status.error) {
    const errors = {
      limited: 'GitHub limited this request. Try again later.',
      timeout: 'GitHub took too long to respond. Try again later.',
      offline: 'Could not reach GitHub. Check your connection.',
      unavailable: 'GitHub could not complete the check. Try again later.',
      invalid: 'Could not read the release version. Check the releases page.',
    }
    return { message: errors[status.error] }
  }
  if (!status.checked_at) return { message: 'No update check yet.' }
  if (!status.release) return { message: 'No public release is available on GitHub yet.' }
  return compareRelease(current, status.release)
}
