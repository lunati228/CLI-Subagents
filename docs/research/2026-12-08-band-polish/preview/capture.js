async page => {
  const results = {}
  for (const name of [
    ...[320, 400, 700, 1000, 1400].flatMap(width => [`loaded-${width}`, `loading-${width}`]),
    'full-meters', 'first-render', 'matched-loaded', 'matched-loading',
  ]) {
    await page.goto(new URL(`${name}.html`, page.url()).href)
    const root = page.locator(name.startsWith('matched') ? '.matched' : '.frame')
    const data = await root.evaluate(frame => {
      const bounds = node => {
        const { x, y, width, height } = node.getBoundingClientRect()
        return [x, y, width, height].map(value => Math.round(value * devicePixelRatio))
      }
      const band = frame.querySelector('[data-key="csa-band"]')
      return {
        frame: bounds(frame),
        band: bounds(band),
        rows: [...band.children].map(row => bounds(row)),
        overflow: [...band.querySelectorAll('div[data-key$="-row"], div[data-key^="csa-band-"]')].some(row => row.scrollWidth > row.clientWidth),
        labels: [...band.querySelectorAll('[data-key^="csa-band-label-"]')].map(label => ({
          text: label.textContent, width: bounds(label)[2],
          clipped: label.scrollWidth > label.clientWidth || label.getBoundingClientRect().height > parseFloat(getComputedStyle(label).lineHeight) + 1,
        })),
        tracks: [...band.querySelectorAll('svg')].map(svg => bounds(svg)),
        buttons: [...band.querySelectorAll('button')].map(button => [button.textContent, bounds(button)]),
        count: [...band.querySelectorAll('[data-key="csa-band-agent-count"]')].map(count => [
          count.textContent, getComputedStyle(count).color, getComputedStyle(count).fontWeight,
        ]),
      }
    })
    if (data.rows.length !== 3 || data.tracks.length !== 3 || data.overflow || data.labels.some(label => label.clipped)) {
      throw new Error(`${name} has a clipped label, overflow, or missing row: ${JSON.stringify(data)}`)
    }
    if (name.startsWith('loaded-') && !data.count.some(([text, color, weight]) => text === '3' && color === 'rgb(236, 168, 46)' && weight === '700')) {
      throw new Error(`${name} is missing the highlighted count`)
    }
    results[name] = data
    if (/-(?:700|1000|1400)$/.test(name) || name.startsWith('matched')) {
      await root.screenshot({ path: `shots/${name}.png`, scale: 'device' })
    }
  }
  for (const width of [320, 400, 700, 1000, 1400]) {
    const loaded = results[`loaded-${width}`]
    const loading = results[`loading-${width}`]
    if (JSON.stringify(loaded.rows) !== JSON.stringify(loading.rows) ||
        JSON.stringify(loaded.tracks) !== JSON.stringify(loading.tracks) ||
        JSON.stringify(loaded.buttons) !== JSON.stringify(loading.buttons)) {
      throw new Error(`The ${width}px band moved while loading: ${JSON.stringify({ loaded, loading })}`)
    }
  }
  const cold = results['first-render']
  if (JSON.stringify(cold.rows) !== JSON.stringify(results['loaded-1000'].rows)) {
    throw new Error('Rows move between the first render and a loaded snapshot')
  }
  await page.goto(new URL('loaded-700.html', page.url()).href)
  for (const expected of ['csa-cost', 'csa-agents', 'csa-quota']) {
    await page.keyboard.press('Tab')
    if (await page.locator(':focus').getAttribute('data-key') !== expected) throw new Error(`Expected focus on ${expected}`)
  }
  return results
}
