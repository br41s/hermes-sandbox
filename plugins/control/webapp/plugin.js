/**
 * Control in the Webapp (app.biglobster.top): the owner's page, with its own entry in the menu.
 *
 * The page is plain HTML that Hermes renders at /control (hermes_cli/bl_control_pages.py), served by the
 * same listener as the Webapp and behind the same sign-in; this shows it in a frame so the menu
 * stays. Boot copies this file to <home>/desktop-plugins/bl-control/ (boot_reconcile.place_app_page).
 *
 * A plain iframe, not the SDK's SandboxedFrame: that one is for other people's pages and drops the
 * session cookie, which this page needs.
 */
import { Button, host, PALETTE_AREA, ROUTES_AREA, SIDEBAR_NAV_AREA } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'

const PATH = '/control'

function ControlPage() {
  return jsx('iframe', {
    className: 'block h-full w-full border-0',
    src: '/control',
    // The page's own paper: it has one look, light, in both themes.
    style: { background: '#f6f3ee' },
    title: 'Control'
  })
}

/**
 * The app ships its Kanban switched off, one switch per browser that no plugin may flip. The Explorador's
 * link in Telegram opens /kanban, where the owner approves its cards, and without the board the app would
 * drop that link on the home screen. So until it is switched on, that address says how.
 *
 * The link arrives as /?abrir=kanban (ops/panel-switch.sh), not as #/kanban: the app takes an address it does
 * not know yet for a chat and goes home before this file loads, and signing in loses what follows the #.
 */
const KANBAN = '/kanban'

function openAskedPage() {
  const url = new URL(window.location.href)

  if (url.searchParams.get('abrir') === 'kanban') {
    url.searchParams.delete('abrir')
    window.history.replaceState(window.history.state, '', url)
    host.navigate(KANBAN)
  }
}

function KanbanOffPage() {
  return jsxs('div', {
    className: 'mx-auto flex h-full max-w-lg flex-col items-start justify-center gap-3 p-6',
    children: [
      jsx('h1', { className: 'text-lg font-semibold', children: 'El tablero está apagado en este navegador' }),
      jsx('p', {
        children: 'Abre los plugins, enciende «Kanban» y vuelve a su entrada del menú. Solo hay que hacerlo una vez en cada navegador.'
      }),
      jsx('p', { children: 'La primera vez, elige el tablero «Explorador» arriba a la izquierda.' }),
      jsx(Button, { onClick: () => host.navigate('/capabilities?tab=plugins'), children: 'Abrir los plugins' })
    ]
  })
}

function standInForKanban(ctx) {
  let remove = null
  const sync = decisions => {
    if (decisions.kanban === true) {
      remove?.()
      remove = null
    } else {
      remove ??= ctx.registerMany([
        { id: 'kanban-off', area: ROUTES_AREA, data: { path: KANBAN }, render: () => jsx(KanbanOffPage, {}) },
        { id: 'kanban-off-nav', area: SIDEBAR_NAV_AREA, data: { path: KANBAN, label: 'Kanban', codicon: 'project' } }
      ])
    }
  }

  sync(host.pluginDecisions.get())
  ctx.onDispose(host.pluginDecisions.listen(sync))
}

export default {
  id: 'bl-control',
  name: 'Control',
  description: 'La página del dueño: qué falla ahora, interruptores, agentes por cliente y gasto.',
  register(ctx) {
    standInForKanban(ctx)
    ctx.registerMany([
      { id: 'page', area: ROUTES_AREA, data: { path: PATH }, render: () => jsx(ControlPage, {}) },
      { id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: PATH, label: 'Control', codicon: 'dashboard' } },
      {
        id: 'open',
        area: PALETTE_AREA,
        data: {
          id: 'bl-control.open',
          label: 'Abrir Control',
          keywords: ['control', 'panel', 'agentes', 'estado', 'reglas', 'bajas'],
          run: () => host.navigate(PATH)
        }
      }
    ])
    openAskedPage()
  }
}
