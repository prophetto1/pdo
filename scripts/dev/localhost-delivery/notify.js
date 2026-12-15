// Only the laptop distribution includes this revision check. Preserve unsaved work until the user reloads.
(() => {
  if (location.hostname === 'localhost' && location.port === '8800') {
    const canonical = new URL(location.href)
    canonical.hostname = '127.0.0.1'
    location.replace(canonical.href)
    return
  }
  const displayed = document.querySelector('meta[name="pdo-local-revision"]')?.content
  if (!displayed) return
  async function check() {
    try {
      const response = await fetch('/release.json', { cache: 'no-store' })
      if (!response.ok) return
      const release = await response.json()
      if (!release.commit || release.commit === displayed || document.getElementById('pdo-local-update')) return
      const button = document.createElement('button')
      button.id = 'pdo-local-update'
      button.type = 'button'
      button.textContent = 'PDO has updated. Reload'
      button.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:2147483647;padding:10px 14px;border:1px solid currentColor;border-radius:6px;color:white;background:#27303d;font:14px system-ui;cursor:pointer'
      button.addEventListener('click', () => location.reload())
      document.body.append(button)
    } catch { /* A switch or disconnected laptop can briefly interrupt a check. */ }
  }
  addEventListener('focus', check)
  setInterval(check, 60000)
})()
