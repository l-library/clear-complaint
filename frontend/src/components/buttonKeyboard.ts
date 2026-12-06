export const activateButton = Object.assign((event: KeyboardEvent) => {
  // #ifdef H5
  if (event.key !== 'Enter' && event.key !== ' ') return
  const target = event.currentTarget
  if (!(target instanceof HTMLElement) || target.hasAttribute('disabled')) return
  event.preventDefault()
  if (!event.repeat) target.click()
  // #endif
}, {
  // #ifdef H5
  // uni-app otherwise normalizes the event, losing the DOM currentTarget and repeat.
  __wwe: true,
  // #endif
})
