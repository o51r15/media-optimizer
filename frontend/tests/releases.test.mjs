import assert from 'node:assert/strict'
import test from 'node:test'
import { author, compareRelease, releaseStatus, repository } from '../src/releases.ts'

const current = '0.1.7.7'
const next = {
  tag_name: 'v0.1.7.10',
  html_url: 'https://example.invalid/',
  assets: [{ name: 'MediaOptimizer-0.1.7.10-setup.exe', size: 400, state: 'uploaded',
    browser_download_url: 'https://example.invalid/setup.exe' }],
}

test('project and release checks use the public project only', () => {
  assert.equal(author, 'https://github.com/Amazing-Earth')
  assert.equal(repository, 'https://github.com/Amazing-Earth/media-optimizer')
})

test('four numbers compare numerically and arbitrary response URLs are ignored', () => {
  const result = compareRelease(current, next)
  assert.equal(result.release, repository + '/releases/tag/v0.1.7.10')
  assert.equal(result.action, 'Download on GitHub')
})

test('0.1.7.8 sends users to the 0.1.7.9 GitHub page without starting a download', () => {
  const release = { tag_name: '0.1.7.9', assets: [
    { name: 'MediaOptimizer-0.1.7.9-setup.exe', size: 100, state: 'uploaded' },
  ] }
  const status = { daily: true, checked_at: 1, release }
  assert.deepEqual(releaseStatus('0.1.7.8', status), {
    message: 'Version 0.1.7.9 is available.',
    release: 'https://github.com/Amazing-Earth/media-optimizer/releases/tag/0.1.7.9',
    action: 'Download on GitHub',
  })
  assert.equal(releaseStatus('0.1.7.9', status).release, undefined)
})

test('three-part tags and versions with a leading v match equivalent builds', () => {
  assert.match(compareRelease('1.2.3.0', { tag_name: 'v1.2.3' }).message, /latest GitHub release/)
  assert.match(compareRelease(current, { tag_name: current }).message, /latest GitHub release/)
  assert.match(compareRelease(current, { tag_name: '0.1.6.99' }).message, /Your build is newer/)
})

test('do not offer earlier, current, draft, malformed or preview releases', () => {
  for (const version of ['0.1.7.10', '0.1.7.11', '0.1.8', '1.0.0', '0.1.7-dev']) {
    assert.equal(compareRelease(version, next).release, undefined)
  }
  for (const data of [null, {}, { ...next, draft: true }, { ...next, prerelease: true },
    { ...next, tag_name: '0.1.7.10-rc' }, { ...next, tag_name: '../other' }]) {
    assert.equal(compareRelease(current, data).release, undefined)
  }
})

test('unavailable, partial and differently named installers only offer release notes', () => {
  for (const change of [{ size: 0 }, { state: 'starter' }, { name: 'MediaOptimizer-test-setup.exe' },
    { name: 'MediaOptimizer-0.1.7.9-setup.exe' }]) {
    const result = compareRelease(current, { ...next, assets: [{ ...next.assets[0], ...change }] })
    assert.ok(result.release)
    assert.equal(result.action, 'View release on GitHub')
  }
})

test('check status distinguishes never checked from no published release', () => {
  assert.match(releaseStatus(current, { daily: true }).message, /No update check/)
  assert.match(releaseStatus(current, { daily: true, checked_at: 1, release: null }).message, /No public release/)
})

test('only successful checks offer a newer installer, even with cached data', () => {
  const saved = { daily: true, checked_at: 1, release: next }
  assert.ok(releaseStatus(current, saved).release)
  for (const error of ['offline', 'limited', 'invalid', 'timeout', 'unavailable']) {
    const result = releaseStatus(current, { ...saved, error })
    assert.ok(result.message)
    assert.equal(result.release, undefined)
  }
})
