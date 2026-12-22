export const STEP = { searching: 'Looking for matching subtitles online', starting: 'Getting ready', reading: 'Step 1 of 2: reading the sound of the movie', comparing: 'Step 2 of 2: comparing the subtitle with the speech' }
export const WORKING = ['queued', 'syncing', 'applying']

export const left = (s: number | null) => {
  if (s == null) return ''
  const h = Math.floor(s / 3600), m = Math.ceil((s % 3600) / 60)
  return `about ${h ? `${h} h ${m} min` : m > 1 ? `${m} min` : 'a minute'} left`
}
