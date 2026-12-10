/**
 * Hermes Cron tools — Dashboard Plugin
 *
 * "Copy to profile" and "Export backup" for cron jobs, in their own tab. This
 * replaces the fork's patch to upstream's CronPage (a per-row copy modal and a
 * header export button), so upstream's cron page stays upstream's. Copying
 * posts to upstream's own POST /api/cron/jobs?profile=<target>, which already
 * accepts every field a copy needs — this plugin has no backend of its own.
 *
 * Plain IIFE, no build step. Uses window.__HERMES_PLUGIN_SDK__ for React +
 * primitives, mirroring the crm plugin bundle.
 */
(function () {
  "use strict";

  const SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK) return;

  const { React } = SDK;
  const h = React.createElement;
  const { Card, CardContent, Badge, Button, Select, SelectOption } = SDK.components;
  const { useState, useEffect, useCallback } = SDK.hooks;

  // --- helpers -------------------------------------------------------------

  function errorText(err) {
    const raw = (err && err.message) ? String(err.message) : String(err || "");
    const m = raw.match(/^(\d{3}):\s*(.*)$/s);
    const body = m ? m[2] : raw;
    try {
      const parsed = JSON.parse(body);
      if (parsed && typeof parsed.detail === "string") return parsed.detail;
    } catch (_e) { /* not JSON */ }
    return body || raw;
  }

  function jobLabel(job) {
    const name = (job.name || "").trim();
    if (name) return name;
    const prompt = (job.prompt || "").trim();
    if (prompt) return prompt.length > 60 ? prompt.slice(0, 60) + "..." : prompt;
    if (job.script) return job.script;
    return job.id || "cron job";
  }

  /**
   * The raw schedule expression a copy can re-ingest (the old backend's
   * `_cron_schedule_expr`): cron → its expr, interval → "every Nm", else the display.
   */
  function scheduleExpr(job) {
    const sched = job.schedule || {};
    const kind = String(sched.kind || "");
    if (kind === "cron") return String(sched.expr || "");
    if (kind === "interval") return "every " + Math.trunc(Number(sched.minutes) || 0) + "m";
    return String(job.schedule_display || sched.display || "");
  }

  /** The create-job body a copy posts: the old `copy_cron_job` field for field. */
  function copyPayload(job) {
    const payload = {
      prompt: job.prompt || "",
      schedule: scheduleExpr(job),
      name: job.name || "",
      deliver: job.deliver || "local",
      no_agent: !!job.no_agent,
    };
    const optional = ["skills", "model", "provider", "base_url", "script", "enabled_toolsets", "workdir"];
    optional.forEach(function (key) {
      if (job[key]) payload[key] = job[key];
    });
    return payload;
  }

  /** The fields the cron page's export wrote, in order, per job. */
  const EXPORT_FIELDS = [
    "id", "name", "prompt", "schedule", "schedule_display", "deliver", "skills", "skill",
    "script", "no_agent", "model", "provider", "base_url", "enabled_toolsets", "workdir",
    "state", "enabled", "last_run_at", "next_run_at", "last_error", "profile",
  ];

  function exportJob(job) {
    const row = {};
    EXPORT_FIELDS.forEach(function (key) { row[key] = job[key]; });
    return row;
  }

  function downloadBackup(profile, jobs) {
    const data = {
      exported_at: new Date().toISOString(),
      profile: profile,
      jobs: jobs.map(exportJob),
    };
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    const date = new Date().toISOString().slice(0, 10);
    a.download = "hermes-cron-" + profile + "-" + date + ".json";
    a.click();
    URL.revokeObjectURL(url);
  }

  /** A row's starting target: the first other profile, else "default". */
  function defaultTarget(profiles, current) {
    const other = profiles.find(function (p) { return p && p.name && p.name !== current; });
    return other ? other.name : "default";
  }

  function changeHandler(setter) {
    return {
      onValueChange: function (v) { setter(v == null ? "" : v); },
      onChange: function (e) {
        setter(e && e.target ? e.target.value : e);
      },
    };
  }

  // --- page ----------------------------------------------------------------

  function CronToolsPage() {
    const [profiles, setProfiles] = useState([]);
    const [profile, setProfile] = useState("default");
    const [jobs, setJobs] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState(null);
    const [notice, setNotice] = useState(null);
    const [targets, setTargets] = useState({});
    const [copyingId, setCopyingId] = useState(null);

    useEffect(function () {
      SDK.fetchJSON("/api/profiles")
        .then(function (data) { setProfiles((data && data.profiles) || []); })
        .catch(function (e) { setError(errorText(e)); });
    }, []);

    const loadJobs = useCallback(function (name) {
      setLoading(true);
      return SDK.fetchJSON("/api/cron/jobs?profile=" + encodeURIComponent(name))
        .then(function (data) { setJobs(Array.isArray(data) ? data : []); setError(null); })
        .catch(function (e) { setError(errorText(e)); })
        .then(function () { setLoading(false); });
    }, []);

    useEffect(function () {
      setTargets({});
      setNotice(null);
      loadJobs(profile);
    }, [profile, loadJobs]);

    const targetFor = function (job) {
      return targets[job.id] || defaultTarget(profiles, profile);
    };

    const copy = function (job) {
      const target = targetFor(job);
      const payload = copyPayload(job);
      if (!payload.schedule) {
        setError("Cannot determine schedule expression for copy");
        return;
      }
      setCopyingId(job.id);
      setError(null);
      setNotice(null);
      SDK.fetchJSON("/api/cron/jobs?profile=" + encodeURIComponent(target), {
        method: "POST",
        // fetch() labels a string body text/plain, which FastAPI will not parse as the job.
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      })
        .then(function () {
          setNotice("Copied to " + target);
          if (target === profile) return loadJobs(profile);
          return null;
        })
        .catch(function (e) { setError(errorText(e)); })
        .then(function () { setCopyingId(null); });
    };

    const targetNames = profiles.map(function (p) { return p.name; }).filter(Boolean);
    const profileNames = targetNames.slice();
    if (profileNames.indexOf(profile) === -1) profileNames.unshift(profile);
    const profileOptions = profileNames.map(function (name) {
      return h(SelectOption, { key: name, value: name }, name);
    });

    const rows = jobs.map(function (job) {
      const target = targetFor(job);
      // Keep the selection showable even before the profile list has loaded.
      if (targetNames.indexOf(target) === -1) targetNames.push(target);
      const state = job.state || (job.enabled === false ? "disabled" : "scheduled");
      return h(Card, { key: job.id, className: "p-3" },
        h(CardContent, { className: "flex flex-col gap-3 p-2" },
          h("div", { className: "flex items-center justify-between gap-2" },
            h("div", { className: "flex flex-col gap-1" },
              h("div", { className: "text-sm font-medium" }, jobLabel(job)),
              h("div", { className: "text-xs text-muted-foreground" },
                job.schedule_display || scheduleExpr(job) || "—")),
            h(Badge, { variant: "outline" }, state)),
          h("div", { className: "flex items-center gap-2" },
            h("span", { className: "text-xs text-muted-foreground" }, "Copy to"),
            h(Select, Object.assign({
              value: target,
              className: "h-8 w-40",
            }, changeHandler(function (v) {
              setTargets(function (prev) {
                const next = Object.assign({}, prev);
                next[job.id] = v;
                return next;
              });
            })), targetNames.map(function (name) {
              return h(SelectOption, { key: name, value: name }, name);
            })),
            h(Button, {
              size: "sm",
              variant: "outline",
              disabled: copyingId === job.id,
              onClick: function () { copy(job); },
            }, copyingId === job.id ? "Copying…" : "Copy"))));
    });

    return h("div", { className: "flex flex-col gap-3 p-4" },
      h(Card, null,
        h(CardContent, { className: "flex items-center gap-2 p-3" },
          h("span", { className: "text-sm font-medium" }, "Profile"),
          h(Select, Object.assign({
            value: profile,
            className: "h-8 w-40",
          }, changeHandler(setProfile)), profileOptions),
          h("div", { className: "flex-1" }),
          h(Button, {
            size: "sm",
            variant: "outline",
            disabled: loading || !jobs.length,
            onClick: function () { downloadBackup(profile, jobs); },
          }, "Export backup"))),

      error && h("div", { className: "text-sm text-red-500" }, error),
      notice && h("div", { className: "text-sm text-green-500" }, notice),

      loading && h("div", { className: "text-sm text-muted-foreground" }, "Loading…"),
      !loading && !jobs.length && h("div", { className: "text-sm text-muted-foreground" },
        "No cron jobs in this profile."),

      rows);
  }

  // -------------------------------------------------------------------------
  // Register
  // -------------------------------------------------------------------------
  if (window.__HERMES_PLUGINS__ && typeof window.__HERMES_PLUGINS__.register === "function") {
    window.__HERMES_PLUGINS__.register("cron-tools", CronToolsPage);
  }
})();
