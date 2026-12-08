// Build hooks/csa-status into plain ES modules for the preview without downloading TypeScript.
// JSX becomes h(...) calls here; Node's own type stripper then removes the types.
// Usage: node build.mjs <source dir> <out dir>
import { mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { stripTypeScriptTypes } from 'node:module'

const [from, to] = process.argv.slice(2).map(p => resolve(p))
mkdirSync(to, { recursive: true })

const isIdStart = c => /[A-Za-z_$]/.test(c)
const isId = c => /[\w$.\-:]/.test(c)
// Tokens after which `<` opens JSX and `/` opens a regex.
const OPENERS = /(?:[(,=:?&|{}[!;>]|=>|\breturn|\bdefault|^)\s*$/

const jsx = src => {
  let i = 0
  const out = []
  const expr = stop => {
    // Copy JavaScript until `stop` at depth 0, turning nested JSX into calls.
    let text = ''
    let depth = 0
    while (i < src.length) {
      const c = src[i]
      if (depth === 0 && stop.includes(c)) return text
      if (c === '/' && src[i + 1] === '/') { const e = src.indexOf('\n', i); text += src.slice(i, e); i = e; continue }
      if (c === '/' && src[i + 1] === '*') { const e = src.indexOf('*/', i) + 2; text += src.slice(i, e); i = e; continue }
      if (c === '"' || c === "'") { const s = i++; while (src[i] !== c) i += src[i] === '\\' ? 2 : 1; i++; text += src.slice(s, i); continue }
      if (c === '`') {
        text += c; i++
        while (src[i] !== '`') {
          if (src[i] === '\\') { text += src.slice(i, i + 2); i += 2 } else if (src[i] === '$' && src[i + 1] === '{') {
            text += '${'; i += 2; text += expr('}'); text += '}'; i++
          } else text += src[i++]
        }
        text += '`'; i++; continue
      }
      if (c === '/' && OPENERS.test(text)) {
        const s = i++
        let cls = false
        while (cls || src[i] !== '/') { if (src[i] === '\\') i++; else if (src[i] === '[') cls = true; else if (src[i] === ']') cls = false; i++ }
        i++; while (/[a-z]/.test(src[i])) i++
        text += src.slice(s, i); continue
      }
      if (c === '<' && (isIdStart(src[i + 1]) || src[i + 1] === '>') && OPENERS.test(text)) { text += element(); continue }
      if ('([{'.includes(c)) depth++
      if (')]}'.includes(c)) depth--
      text += c; i++
    }
    return text
  }
  const name = () => { const s = i; while (isId(src[i])) i++; return src.slice(s, i) }
  const ws = () => { while (/\s/.test(src[i])) i++ }
  const element = () => {
    i++ // <
    const tag = src[i] === '>' ? '' : name()
    const props = []
    for (;;) {
      ws()
      if (src[i] === '/' && src[i + 1] === '>') { i += 2; return call(tag, props, []) }
      if (src[i] === '>') { i++; break }
      if (src[i] === '{') { i++; ws(); props.push(expr('}').trim()); i++; continue } // {...spread}
      const key = name()
      if (src[i] !== '=') { props.push(`${JSON.stringify(key)}: true`); continue }
      i++
      if (src[i] === '{') { i++; props.push(`${JSON.stringify(key)}: (${expr('}')})`); i++ } else {
        const q = src[i++]; const s = i; while (src[i] !== q) i++
        props.push(`${JSON.stringify(key)}: ${JSON.stringify(src.slice(s, i))}`); i++
      }
    }
    const children = []
    for (;;) {
      if (src[i] === '<' && src[i + 1] === '/') { i = src.indexOf('>', i) + 1; return call(tag, props, children) }
      if (src[i] === '<') { children.push(element()); continue }
      if (src[i] === '{') {
        i++
        const inner = expr('}').trim(); i++
        if (inner && !/^\/\*[\s\S]*\*\/$/.test(inner)) children.push(`(${inner})`)
        continue
      }
      const s = i; while (src[i] !== '<' && src[i] !== '{') i++
      const lines = src.slice(s, i).split(/\r?\n/)
      const kept = lines.map((line, n) => {
        let t = line.replace(/\t/g, ' ')
        if (n > 0) t = t.replace(/^\s+/, '')
        if (n < lines.length - 1) t = t.replace(/\s+$/, '')
        return t
      }).filter(t => t !== '')
      const text = kept.join(' ')
      if (text.trim() !== '' || (lines.length === 1 && text !== '')) children.push(JSON.stringify(text))
    }
  }
  const call = (tag, props, children) => {
    const type = tag === '' ? 'Fragment' : /^[a-z]/.test(tag) && !tag.includes('.') ? JSON.stringify(tag) : tag
    return `h(${type}, ${props.length ? `{ ${props.join(', ')} }` : 'null'}${children.map(c => `, ${c}`).join('')})`
  }
  out.push(expr(''))
  return out.join('')
}

for (const file of readdirSync(from).filter(f => /\.tsx?$/.test(f))) {
  const source = readFileSync(join(from, file), 'utf8')
  const code = stripTypeScriptTypes(file.endsWith('.tsx') ? jsx(source) : source, { mode: 'transform' })
  writeFileSync(join(to, file.replace(/\.tsx?$/, '.js')), code)
}
