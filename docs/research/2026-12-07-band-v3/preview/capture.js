async page => {
  const results = []
  for (const [name, selector, save] of [
    ...[400, 435, 465, 483, 700, 1000, 1400, 2000]
      .map(width => [`band-${width}`, '.frame', [700, 1000, 1400].includes(width)]),
    ...[700, 1000, 1400].map(width => [`original-${width}`, '.frame', true]),
    ['spend', '.frame', true], ['agents-continued', '.frame', true], ['agents-detail', '.frame', true],
    ['before-after', '.comparison', true],
  ]) {
    await page.goto(new URL(`${name}.html`, page.url()).href)
    if (save) await page.locator(selector).screenshot({ path: `shots/${name}.png`, scale: 'device' })
    const sizes = await page.locator(selector).evaluate(frame => {
      const box = frame.querySelector('[data-key="csa-band"]')
      const bounds = node => {
        const { x, y, width, height } = node.getBoundingClientRect()
        return [x, y, width, height].map(value => Math.round(value * devicePixelRatio))
      }
      return {
        frame: bounds(frame),
        band: box && bounds(box),
        tracks: [...frame.querySelectorAll('svg')].map(svg => bounds(svg)[2]),
        rows: box && [...box.children].map(row => ({
          bounds: bounds(row),
          items: [...row.children].map(bounds),
          overflow: row.scrollWidth > row.clientWidth,
        })),
        buttons: [...frame.querySelectorAll('button')].map(button => [button.textContent, bounds(button)]),
        truncated: [...frame.querySelectorAll('span')].filter(span =>
          span.style.textOverflow === 'ellipsis' && span.scrollWidth > span.clientWidth).map(span => span.textContent),
        spendRows: [...frame.querySelectorAll('[data-key^="cost-"]')].map(entry => ({
          model: entry.firstElementChild.firstElementChild.textContent,
          amount: entry.firstElementChild.lastElementChild.textContent,
          note: entry.children[1]?.textContent,
          overflow: entry.scrollWidth > entry.clientWidth,
        })),
        agentTitle: [...frame.querySelectorAll('button[data-key^="csa-open-job-"] span')].map(title => ({
          text: title.textContent,
          lines: Math.round(title.getBoundingClientRect().height / parseFloat(getComputedStyle(title).lineHeight)),
          overflow: title.scrollWidth > title.clientWidth,
        })),
      }
    })
    if (sizes.rows?.some(row => row.overflow)) throw new Error(`${name} has a horizontally overflowing row`)
    if (sizes.rows && sizes.truncated.length) throw new Error(`${name} truncates ${sizes.truncated.join(', ')}`)
    if (['band-700', 'band-1000', 'band-1400', 'before-after'].includes(name)) {
      if (sizes.tracks?.join() !== '120,120,120') throw new Error(`${name} does not show three 120px tracks`)
      if (sizes.rows?.length !== 3) throw new Error(`${name} does not show three rows`)
    }
    if (sizes.spendRows.some(row => row.overflow || row.amount.includes('—'))) throw new Error('Invalid Spend layout')
    if (name === 'agents-continued' && (sizes.agentTitle.length !== 1 || sizes.agentTitle[0].lines !== 2 || sizes.agentTitle[0].overflow)) {
      throw new Error('The continued job should have one actionable title on two lines')
    }
    results.push({ name, ...sizes })
  }
  await page.goto(new URL('band-700.html', page.url()).href)
  for (const name of ['csa-cost', 'csa-agents', 'csa-quota']) {
    await page.keyboard.press('Tab')
    if (await page.locator(':focus').getAttribute('data-key') !== name) throw new Error(`Expected keyboard focus on ${name}`)
  }
  return results
}
