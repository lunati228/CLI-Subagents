async page => {
  const results = []
  for (const name of ['usage-480', 'usage-refreshing-480']) {
    await page.goto(new URL(name + '.html', page.url()).href)
    const pane = page.locator('.frame')
    const layout = await pane.evaluate(frame => ({
      width: frame.getBoundingClientRect().width * devicePixelRatio,
      overflow: [...frame.querySelectorAll('div, span')].filter(el => el.scrollWidth > el.clientWidth + 1 &&
        (el.tagName === 'DIV' || el.style.textOverflow === 'ellipsis')).map(el => el.textContent),
      sections: [...frame.querySelectorAll('[data-key^="section-"]')].map(el => el.dataset.key),
      text: frame.innerText,
    }))
    const expectedOrder = ['claude', 'codex', 'neon', 'deepseek', 'agy-claude', 'other']
    if (layout.sections.join() !== expectedOrder.map(key => `section-${key}`).join()) throw new Error('Sections out of order')
    if (layout.width !== 480 || layout.overflow.length) throw new Error(JSON.stringify(layout))
    for (const text of ['100% used', 'CLI seat · weekly', '34%', /* the live key's month and week figures, redacted */ 'api-key · all time']) {
      if (!layout.text.includes(text)) throw new Error(`Missing ${text}`)
    }
    const busy = name.includes('refreshing')
    if (await pane.getByRole('button', { name: 'Refresh' }).count() !== Number(!busy)) throw new Error('Incorrect Refresh action')
    if (layout.text.includes('Refreshing…') !== busy) throw new Error('Incorrect refresh status')
    await pane.screenshot({ path: `shots/${name}.png`, scale: 'device' })
    results.push({ name, width: layout.width, overflow: layout.overflow, sections: layout.sections, busy })
  }
  return results
}
