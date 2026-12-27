/**
 * Control — Dashboard Plugin
 *
 * The menu entry for the owner's page. The page itself is plain HTML that Hermes renders at
 * /control (hermes_cli/bl_control_pages.py); this tab shows it in a frame so the panel's menu stays.
 *
 * Plain IIFE, no build step, like the cron-tools plugin bundle.
 */
(function () {
  "use strict";

  const SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK) return;

  const h = SDK.React.createElement;

  function ControlPage() {
    return h("div", { className: "flex flex-col gap-2 p-2", style: { height: "calc(100dvh - 6rem)" } },
      h("iframe", {
        src: "/control",
        title: "Control",
        style: { flex: 1, width: "100%", border: 0, borderRadius: "8px", background: "#f6f3ee" },
      }),
      h("a", { href: "/control", className: "text-sm text-muted-foreground underline" },
        "Abrir a página completa"));
  }

  if (window.__HERMES_PLUGINS__ && typeof window.__HERMES_PLUGINS__.register === "function") {
    window.__HERMES_PLUGINS__.register("control", ControlPage);
  }
})();
