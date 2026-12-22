export const name = (language: string) => {
  if (language === 'und') return 'Unknown language'
  try { return new Intl.DisplayNames(['en'], { type: 'language' }).of(language) ?? language } catch { return language }
}
export const and = (names: string[]) => names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names.at(-1)}` : names.join('')
export const languageNames = (codes: string[]) => and(codes.map(name))
