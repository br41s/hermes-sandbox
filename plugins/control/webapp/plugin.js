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
import { host, PALETTE_AREA, ROUTES_AREA, SIDEBAR_NAV_AREA } from '@hermes/plugin-sdk'
import { jsx } from 'react/jsx-runtime'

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

export default {
  id: 'bl-control',
  name: 'Control',
  description: 'La página del dueño: qué falla ahora, interruptores, agentes por cliente y gasto.',
  register(ctx) {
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
  }
}
