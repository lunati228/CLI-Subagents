async page => {
  const results = {}
  for (const name of ['agents-540', 'agents-869', 'agents-expanded-540', 'agents-expanded-869', 'agents-all-540',
    'detail-loading-540', 'detail-540', 'detail-869']) {
    await page.goto(new URL(`${name}.html`, page.url()).href)
    const pane = page.locator('.pane')
    const data = await pane.evaluate(root => {
      const px = value => Math.round(value * devicePixelRatio)
      const left = node => px(node.getBoundingClientRect().left)
      const cards = [...root.querySelectorAll('[data-key^="csa-card-"]')].map(card => {
        const box = card.getBoundingClientRect()
        const lines = [...card.querySelectorAll(':scope > div > button > .text')]
        const status = card.querySelector(':scope > div:last-child .text')
        return {
          key: card.dataset.key,
          rect: [box.left, box.top, box.width, box.height].map(px),
          lineLefts: lines.map(left),
          model: lines[0]?.firstElementChild ? [lines[0].firstElementChild.textContent, getComputedStyle(lines[0].firstElementChild).color,
            getComputedStyle(lines[0].firstElementChild).fontWeight] : null,
          statusRight: status ? px(status.getBoundingClientRect().right) : null,
          overflow: card.scrollWidth > card.clientWidth + 1,
        }
      })
      const gaps = cards.slice(1).map((card, i) => card.rect[1] - (cards[i].rect[1] + cards[i].rect[3]))
      return { size: [root.clientWidth, root.clientHeight].map(px), cards, gaps }
    })
    for (const card of data.cards) {
      if (new Set(card.lineLefts).size > 1) throw new Error(`${name}: ${card.key} lines start at ${card.lineLefts}`)
      if (card.overflow) throw new Error(`${name}: ${card.key} overflows`)
      if (card.model && card.model[1] !== 'rgb(236, 168, 46)') throw new Error(`${name}: ${card.key} model is not amber`)
    }
    if (new Set(data.cards.map(card => card.statusRight)).size > 1) throw new Error(`${name}: ages and outcomes are not one column`)
    results[name] = data
    await pane.screenshot({ path: `shots/${name}.png`, scale: 'device' })
  }
  // Keyboard: the scope toggle first, then each card's first line, and the ring is visible.
  await page.goto(new URL('agents-540.html', page.url()).href)
  const order = []
  for (let i = 0; i < 4; i++) {
    await page.keyboard.press('Tab')
    order.push(await page.evaluate(() => [document.activeElement.dataset.key, getComputedStyle(document.activeElement).outlineStyle]))
  }
  results.focus = order
  await page.keyboard.press('Tab')
  await page.locator('.pane').screenshot({ path: 'shots/agents-focus-540.png', scale: 'device' })
  return results
}
