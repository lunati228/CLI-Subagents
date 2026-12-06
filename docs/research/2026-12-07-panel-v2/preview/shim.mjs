// Stand-in for the mod API's state helpers: one in-memory store keyed by atom key.
export const store = new Map()
export const atom = (definition, initial) => ({ key: definition.key, initial })
export const read = async (_$, a) => (store.has(a.key) ? store.get(a.key) : a.initial)
export const update = async (_$, a, fn) => {
  const next = fn(store.has(a.key) ? store.get(a.key) : a.initial)
  store.set(a.key, next)
  return next
}
