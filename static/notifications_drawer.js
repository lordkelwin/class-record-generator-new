/**
 * USeP College of Engineering — Faculty & Oversight Notifications Drawer
 * Polls GET /api/notifications?limit=40 with X-Idle-Ignore: 1 every 45s while visible,
 * renders unread badge & PST timestamps, supports mark-read/mark-all-read,
 * and routes directly to the target course/ribbon/step inside Faculty Studio.
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.UsepNotifications = api;
  }
  if (root && typeof root === "object") {
    root.UsepNotifications = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const POLL_INTERVAL_MS = 45000;
  const SYLLABUS_STEP_TABS = {
    "tab-syllabus": true,
    "tab-assessments": true,
    "tab-gantt": true,
    "tab-gradebook": true,
    "tab-receipt-ack": true,
    "tab-tos": true,
    "tab-cloreport": true,
    "tab-cdio-iga-report": true,
    "tab-cqi": true
  };

  const state = {
    initialized: false,
    listenersBound: false,
    drawerOpen: false,
    loading: false,
    notifications: [],
    unreadCount: 0,
    lastFetchedMs: 0,
    pollTimerId: null
  };

  function getDoc() {
    if (typeof document !== "undefined" && document) return document;
    if (root && root.document) return root.document;
    return null;
  }

  function getWin() {
    if (typeof window !== "undefined" && window) return window;
    return root || globalThis;
  }

  function getFetch() {
    if (typeof fetch === "function") return fetch;
    const win = getWin();
    if (win && typeof win.fetch === "function") return win.fetch.bind(win);
    return null;
  }

  function escHtml(value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function resolveCsrfToken() {
    const win = getWin();
    if (win && typeof win.CSRF_TOKEN === "string" && win.CSRF_TOKEN) {
      return win.CSRF_TOKEN;
    }
    const doc = getDoc();
    if (doc && typeof doc.querySelector === "function") {
      const meta = doc.querySelector('meta[name="csrf-token"]');
      if (meta && typeof meta.getAttribute === "function") {
        const val = meta.getAttribute("content");
        if (val) return val;
      }
      const input = doc.querySelector('input[name="_csrf"]');
      if (input && input.value) return input.value;
    }
    return "";
  }

  function isReadItem(n) {
    return Boolean(n && (n.is_read === true || n.read === true));
  }

  function computeUnreadCount(list, serverCount) {
    if (typeof serverCount === "number" && Number.isFinite(serverCount) && serverCount >= 0) {
      return serverCount;
    }
    if (!Array.isArray(list)) return 0;
    return list.reduce(function (acc, item) {
      return acc + (isReadItem(item) ? 0 : 1);
    }, 0);
  }

  function formatEventLabel(n) {
    const raw = (n && (n.event_label || n.category || n.event_type || n.type)) || "Update";
    return String(raw)
      .replace(/[_-]+/g, " ")
      .replace(/\b\w/g, function (c) { return c.toUpperCase(); });
  }

  function updateBadge() {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return;
    const badge = doc.getElementById("notifUnreadBadge");
    if (!badge) return;

    const count = Math.max(0, Number(state.unreadCount) || 0);
    if (count > 0) {
      badge.textContent = count > 99 ? "99+" : String(count);
      if (badge.style) badge.style.display = "inline-flex";
    } else {
      badge.textContent = "0";
      if (badge.style) badge.style.display = "none";
    }
  }

  function renderDrawer() {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return;
    const drawer = doc.getElementById("notificationDrawer");
    if (!drawer) return;

    const unread = Math.max(0, Number(state.unreadCount) || 0);
    const items = Array.isArray(state.notifications) ? state.notifications : [];

    const headHtml = [
      '<div class="notif-drawer-head">',
      '  <h3 class="notif-drawer-title">',
      '    <span>🔔 Notifications</span>',
      unread > 0 ? `<span class="notif-course-badge">${unread} unread</span>` : "",
      '  </h3>',
      '  <div class="notif-drawer-actions">',
      `    <button type="button" class="notif-mark-all-btn" data-notif-action="mark-all"${unread === 0 ? " disabled" : ""}>Mark All as Read</button>`,
      '  </div>',
      '</div>'
    ].join("\n");

    let listHtml = "";
    if (state.loading && items.length === 0) {
      listHtml = '<div class="notif-empty">Loading notifications...</div>';
    } else if (items.length === 0) {
      listHtml = '<div class="notif-empty">No notifications yet. Syllabus approvals, student acknowledgments, and CQI reminders will appear here.</div>';
    } else {
      listHtml = '<div class="notif-drawer-list">' + items.map(function (n) {
        const id = escHtml(n.id || n.notif_id || "");
        const read = isReadItem(n);
        const eventLbl = escHtml(formatEventLabel(n));
        const courseBadge = n.course_code || n.course_label
          ? `<span class="notif-course-badge">${escHtml(n.course_code || n.course_label)}</span>`
          : "";
        const title = escHtml(n.title || "OBE Notification");
        const message = escHtml(n.message || n.body || "");
        const timePst = escHtml(n.created_at_display || n.created_at_pst || n.created_at || "");

        return [
          `<div class="notif-item${read ? "" : " is-unread"}" data-notif-id="${id}" role="button" tabindex="0">`,
          '  <div class="notif-item-top">',
          '    <div class="notif-item-badges">',
          read ? "" : '      <span class="notif-unread-dot" aria-label="Unread"></span>',
          `      <span class="notif-event-pill">${eventLbl}</span>`,
          courseBadge ? `      ${courseBadge}` : "",
          '    </div>',
          !read ? `    <button type="button" class="notif-mark-btn" data-notif-action="mark-read" data-notif-id="${id}">Mark as Read</button>` : "",
          '  </div>',
          `  <div class="notif-item-title">${title}</div>`,
          message ? `  <div class="notif-item-msg">${message}</div>` : "",
          '  <div class="notif-item-foot">',
          `    <span class="notif-time-pst">${timePst}</span>`,
          '  </div>',
          '</div>'
        ].filter(Boolean).join("\n");
      }).join("\n") + "</div>";
    }

    drawer.innerHTML = headHtml + "\n" + listHtml;
  }

  async function refresh(options) {
    const opts = options || {};
    const fetchFn = getFetch();
    if (!fetchFn) return null;

    state.loading = true;
    if (state.drawerOpen && state.notifications.length === 0) {
      renderDrawer();
    }

    try {
      const headers = {
        "X-Idle-Ignore": "1"
      };
      const res = await fetchFn("/api/notifications?limit=40", {
        method: "GET",
        headers: headers,
        credentials: "same-origin"
      });
      if (!res || !res.ok) {
        state.loading = false;
        return null;
      }
      const data = await res.json();
      const list = Array.isArray(data)
        ? data
        : (Array.isArray(data.notifications) ? data.notifications : (Array.isArray(data.items) ? data.items : []));
      state.notifications = list;
      state.unreadCount = computeUnreadCount(list, data && data.unread_count);
      state.lastFetchedMs = Date.now();
      state.loading = false;

      updateBadge();
      if (state.drawerOpen || opts.render) {
        renderDrawer();
      }
      return data;
    } catch (_) {
      state.loading = false;
      return null;
    }
  }

  function findNotificationById(notifId) {
    const key = String(notifId || "");
    for (let i = 0; i < state.notifications.length; i++) {
      const item = state.notifications[i];
      if (item && String(item.id || item.notif_id || "") === key) {
        return item;
      }
    }
    return null;
  }

  async function markRead(notifId) {
    const id = String(notifId || "").trim();
    if (!id) return false;

    const item = findNotificationById(id);
    if (item && !isReadItem(item)) {
      item.is_read = true;
      item.read = true;
      state.unreadCount = computeUnreadCount(state.notifications);
      updateBadge();
      renderDrawer();
    }

    const fetchFn = getFetch();
    if (!fetchFn) return true;

    const headers = { "Content-Type": "application/json" };
    const csrf = resolveCsrfToken();
    if (csrf) headers["X-CSRF-Token"] = csrf;

    try {
      const res = await fetchFn(`/api/notifications/${encodeURIComponent(id)}/read`, {
        method: "POST",
        headers: headers,
        credentials: "same-origin",
        body: JSON.stringify({ is_read: true })
      });
      if (res && res.ok) {
        try {
          const payload = await res.json();
          if (payload && typeof payload.unread_count === "number") {
            state.unreadCount = payload.unread_count;
            updateBadge();
          }
        } catch (_) {}
      }
      return Boolean(res && res.ok);
    } catch (_) {
      return false;
    }
  }

  async function markAllRead() {
    state.notifications.forEach(function (item) {
      if (item) {
        item.is_read = true;
        item.read = true;
      }
    });
    state.unreadCount = 0;
    updateBadge();
    renderDrawer();

    const fetchFn = getFetch();
    if (!fetchFn) return true;

    const headers = { "Content-Type": "application/json" };
    const csrf = resolveCsrfToken();
    if (csrf) headers["X-CSRF-Token"] = csrf;

    try {
      const res = await fetchFn("/api/notifications/read-all", {
        method: "POST",
        headers: headers,
        credentials: "same-origin",
        body: JSON.stringify({ all: true })
      });
      return Boolean(res && res.ok);
    } catch (_) {
      return false;
    }
  }

  function closeDrawer() {
    const doc = getDoc();
    state.drawerOpen = false;
    if (!doc || typeof doc.getElementById !== "function") return;
    const drawer = doc.getElementById("notificationDrawer");
    const bell = doc.getElementById("btnNotificationBell");
    if (drawer && drawer.style) {
      drawer.style.display = "none";
    }
    if (bell && typeof bell.setAttribute === "function") {
      bell.setAttribute("aria-expanded", "false");
    }
  }

  function openDrawer() {
    const doc = getDoc();
    state.drawerOpen = true;
    if (doc && typeof doc.getElementById === "function") {
      const drawer = doc.getElementById("notificationDrawer");
      const bell = doc.getElementById("btnNotificationBell");
      if (drawer && drawer.style) {
        drawer.style.display = "block";
      }
      if (bell && typeof bell.setAttribute === "function") {
        bell.setAttribute("aria-expanded", "true");
      }
    }
    renderDrawer();
    refresh({ render: true });
  }

  function toggleDrawer(evt) {
    if (evt && typeof evt.stopPropagation === "function") {
      evt.stopPropagation();
    }
    if (state.drawerOpen) {
      closeDrawer();
    } else {
      openDrawer();
    }
    return state.drawerOpen;
  }

  async function openNotification(notifOrId) {
    const n = typeof notifOrId === "object" && notifOrId !== null
      ? notifOrId
      : findNotificationById(notifOrId);
    if (!n) return false;

    const id = n.id || n.notif_id;
    if (id && !isReadItem(n)) {
      markRead(id);
    }
    closeDrawer();

    const win = getWin();
    const courseId = n.course_id ? String(n.course_id) : "";
    const targetRibbon = n.target_ribbon ? String(n.target_ribbon) : (n.ribbon ? String(n.ribbon) : "");
    const targetTab = n.target_tab ? String(n.target_tab) : (n.tab ? String(n.tab) : "");

    if (courseId && win && typeof win.loadCourse === "function") {
      if (win.currentCourseId !== courseId) {
        try {
          await win.loadCourse(courseId);
        } catch (_) {}
      }
    }

    if (targetRibbon === "ribbon-approvals" || targetTab === "tab-approvals") {
      if (win && typeof win.switchRibbon === "function") {
        win.switchRibbon("ribbon-approvals", "tab-approvals");
      }
      if (win && typeof win.loadApprovalRequests === "function") {
        win.loadApprovalRequests(true);
      }
      return true;
    }

    if (targetTab && SYLLABUS_STEP_TABS[targetTab]) {
      if (win && typeof win.switchSyllabusStep === "function") {
        win.switchSyllabusStep(targetTab);
      } else if (win && typeof win.switchRibbon === "function") {
        win.switchRibbon(targetRibbon || "ribbon-syllabus", targetTab);
      }
      return true;
    }

    if (targetRibbon && win && typeof win.switchRibbon === "function") {
      win.switchRibbon(targetRibbon, targetTab || undefined);
      return true;
    }

    return true;
  }

  function handleDrawerClick(evt) {
    if (!evt) return;
    const target = evt.target;
    if (!target) return;

    const actionEl = typeof target.closest === "function"
      ? target.closest("[data-notif-action]")
      : null;

    if (actionEl) {
      if (typeof evt.stopPropagation === "function") evt.stopPropagation();
      const action = actionEl.getAttribute("data-notif-action");
      if (action === "mark-all") {
        markAllRead();
        return;
      }
      if (action === "mark-read") {
        const id = actionEl.getAttribute("data-notif-id");
        markRead(id);
        return;
      }
    }

    const itemEl = typeof target.closest === "function"
      ? target.closest(".notif-item[data-notif-id]")
      : null;
    if (itemEl) {
      const id = itemEl.getAttribute("data-notif-id");
      openNotification(id);
    }
  }

  function bindEvents() {
    if (state.listenersBound) return;
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return;
    const bell = doc.getElementById("btnNotificationBell");
    if (!bell) return;

    state.listenersBound = true;

    if (typeof bell.addEventListener === "function") {
      bell.addEventListener("click", toggleDrawer);
    }

    const drawer = doc.getElementById("notificationDrawer");
    if (drawer && typeof drawer.addEventListener === "function") {
      drawer.addEventListener("click", handleDrawerClick);
      drawer.addEventListener("keydown", function (evt) {
        if (evt && (evt.key === "Enter" || evt.key === " ")) {
          const itemEl = evt.target && typeof evt.target.closest === "function"
            ? evt.target.closest(".notif-item[data-notif-id]")
            : null;
          if (itemEl) {
            evt.preventDefault();
            openNotification(itemEl.getAttribute("data-notif-id"));
          }
        }
      });
    }

    if (typeof doc.addEventListener === "function") {
      doc.addEventListener("click", function (evt) {
        if (!state.drawerOpen) return;
        const wrapper = doc.getElementById("notifBellWrapper");
        if (wrapper && typeof wrapper.contains === "function" && evt && evt.target && wrapper.contains(evt.target)) {
          return;
        }
        closeDrawer();
      });

      doc.addEventListener("keydown", function (evt) {
        if (state.drawerOpen && evt && evt.key === "Escape") {
          closeDrawer();
        }
      });

      doc.addEventListener("visibilitychange", function () {
        if (!doc.hidden && state.initialized) {
          if ((Date.now() - state.lastFetchedMs) >= POLL_INTERVAL_MS) {
            refresh();
          }
        }
      });
    }
  }

  function startPolling() {
    if (state.pollTimerId !== null) {
      clearInterval(state.pollTimerId);
      state.pollTimerId = null;
    }
    state.pollTimerId = setInterval(function () {
      const doc = getDoc();
      if (doc && doc.hidden) return;
      refresh();
    }, POLL_INTERVAL_MS);
  }

  function init(options) {
    const opts = options || {};
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return false;
    const bell = doc.getElementById("btnNotificationBell");
    if (!bell) return false;

    state.initialized = true;
    bindEvents();
    if (!opts.skipPolling) {
      startPolling();
    }
    if (!opts.skipInitialFetch) {
      refresh();
    }
    return true;
  }

  const doc = getDoc();
  if (doc) {
    const maybeBoot = function () {
      if (!state.initialized && typeof doc.getElementById === "function" && doc.getElementById("btnNotificationBell")) {
        init();
      }
    };
    if (doc.readyState && doc.readyState !== "loading") {
      maybeBoot();
    } else if (typeof doc.addEventListener === "function") {
      doc.addEventListener("DOMContentLoaded", maybeBoot);
    }
  }

  return {
    init: init,
    refresh: refresh,
    toggleDrawer: toggleDrawer,
    closeDrawer: closeDrawer,
    markRead: markRead,
    markAllRead: markAllRead,
    openNotification: openNotification
  };
});
