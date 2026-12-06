import { useCallback, useEffect, useState } from "react";
import { authorizedFetch } from "../authClient";

export default function NotificationsPanel({
  session,
  currentUser,
  sessionCallbacks,
  onUnreadCountChange,
  syncTick = 0,
}) {
  const canTestDispatch =
    currentUser &&
    (currentUser.role === "ADMIN" || currentUser.role === "DISASTER_MANAGEMENT_OFFICER");
  const [notifications, setNotifications] = useState([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [notice, setNotice] = useState("");
  const [prefs, setPrefs] = useState(null);
  const [capabilities, setCapabilities] = useState(null);
  const [deliveries, setDeliveries] = useState([]);
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);

  const loadNotifications = useCallback(() => {
    let cancelled = false;
    const qs = unreadOnly ? "?unread_only=true" : "";
    Promise.all([
      authorizedFetch(`/api/notifications${qs}`, {}, session, sessionCallbacks).then((r) =>
        r.json()
      ),
      authorizedFetch("/api/notifications/preferences", {}, session, sessionCallbacks).then((r) =>
        r.json()
      ),
      authorizedFetch("/api/notifications/deliveries?limit=15", {}, session, sessionCallbacks).then(
        (r) => r.json()
      ),
    ])
      .then(([notifData, prefData, dlvData]) => {
        if (cancelled) return;
        if (notifData?.success) {
          setNotifications(notifData.notifications || []);
          setUnreadCount(notifData.unread_count || 0);
          setNotice(notifData.notice || "");
          setCapabilities(notifData.channel_capabilities || null);
          onUnreadCountChange?.(notifData.unread_count || 0);
        }
        if (prefData?.success) {
          setPrefs(prefData.preferences);
        }
        if (dlvData?.success) {
          setDeliveries(dlvData.deliveries || []);
        }
        setError("");
        setLoading(false);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || "Failed to load notifications.");
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [unreadOnly, session, sessionCallbacks, onUnreadCountChange]);

  useEffect(() => {
    return loadNotifications();
  }, [loadNotifications, refreshTick, syncTick]);

  const handleTestDispatch = () => {
    setFeedback("");
    authorizedFetch(
      "/api/notifications/test",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      },
      session,
      sessionCallbacks
    )
      .then(async (r) => {
        const d = await r.json();
        if (!r.ok || !d?.success) throw new Error(d?.error || `HTTP ${r.status}`);
        return d;
      })
      .then((d) => {
        setActionError("");
        setFeedback(
          `Diagnostic notification ${d.notification_id} recorded (${(d.deliveries || []).length} channel evaluations).`
        );
        setRefreshTick((t) => t + 1);
      })
      .catch((err) => {
        setActionError(err?.message || "Failed to send diagnostic notification.");
      });
  };

  const handleMarkRead = (notificationId) => {
    setFeedback("");
    setActionError("");
    authorizedFetch(
      `/api/notifications/${encodeURIComponent(notificationId)}/read`,
      { method: "POST" },
      session,
      sessionCallbacks
    )
      .then(async (r) => {
        const d = await r.json();
        if (!r.ok || !d?.success) throw new Error(d?.error || `HTTP ${r.status}`);
        return d;
      })
      .then(() => {
        setRefreshTick((t) => t + 1);
      })
      .catch((err) => {
        setActionError(err?.message || "Failed to mark notification as read.");
      });
  };

  const handleSavePrefs = (field, value) => {
    setFeedback("");
    setActionError("");
    authorizedFetch(
      "/api/notifications/preferences",
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ [field]: value }),
      },
      session,
      sessionCallbacks
    )
      .then(async (r) => {
        const d = await r.json();
        if (!r.ok || !d?.success) throw new Error(d?.error || `HTTP ${r.status}`);
        return d;
      })
      .then((d) => {
        setPrefs(d.preferences);
        setFeedback("Saved in-app notification preferences.");
      })
      .catch((err) => {
        setActionError(err?.message || "Failed to save notification preferences.");
      });
  };

  return (
    <section className="ops-section">
      <div className="ops-card">
        <div className="ops-header-row">
          <div>
            <h3>In-App Operational Notification Centre</h3>
            <p className="ops-subtitle">
              {notice || "In-app notifications only. External SMS, email, and push gateways are NOT configured."}
            </p>
          </div>
          <div className="ops-header-badges">
            <span className="ops-count-badge">{unreadCount} Unread</span>
            <label className="ops-inline-check">
              <input
                type="checkbox"
                checked={unreadOnly}
                onChange={(e) => setUnreadOnly(e.target.checked)}
              />
              Unread only
            </label>
          </div>
        </div>

        {loading && <div className="ops-state-box">Loading notifications...</div>}
        {error && <div className="ops-state-box ops-state-error">{error}</div>}
        {actionError && <div className="ops-feedback ops-feedback-err">{actionError}</div>}
        {feedback && <div className="ops-feedback ops-feedback-ok">{feedback}</div>}

        {!loading && !error && (
          <div className="ops-split-layout">
            <div className="ops-list-pane">
              {notifications.length === 0 ? (
                <div className="ops-state-box">No in-app notifications in this view.</div>
              ) : (
                notifications.map((n) => (
                  <div
                    key={n.notification_id}
                    className={`ops-list-item ${n.is_read ? "" : "active"}`}
                  >
                    <div className="ops-item-top">
                      <span className="ops-id-tag">{n.notification_type}</span>
                      <span>{n.is_read ? "Read" : "Unread"}</span>
                    </div>
                    <div className="ops-item-title">{n.title}</div>
                    <p className="ops-description" style={{ margin: "4px 0" }}>
                      {n.message}
                    </p>
                    <div className="ops-item-meta">
                      <span>{n.created_at}</span>
                      {!n.is_read && (
                        <button
                          type="button"
                          className="btn-ops-secondary"
                          onClick={() => handleMarkRead(n.notification_id)}
                        >
                          Mark Read
                        </button>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>

            <div className="ops-detail-pane">
              <div className="ops-workflow-form">
                <h5>Notification Preferences &amp; Delivery Channels</h5>
                {prefs && (
                  <div className="ops-pref-list">
                    <label className="ops-inline-check">
                      <input
                        type="checkbox"
                        checked={Boolean(prefs.in_app_enabled)}
                        onChange={(e) => handleSavePrefs("in_app_enabled", e.target.checked)}
                      />
                      Enable In-App Notifications
                    </label>
                    <label className="ops-inline-check" style={{ marginLeft: "12px" }}>
                      <input
                        type="checkbox"
                        checked={Boolean(prefs.email_enabled)}
                        onChange={(e) => handleSavePrefs("email_enabled", e.target.checked)}
                      />
                      Email Opt-In
                    </label>
                    <label className="ops-inline-check" style={{ marginLeft: "12px" }}>
                      <input
                        type="checkbox"
                        checked={Boolean(prefs.sms_enabled)}
                        onChange={(e) => handleSavePrefs("sms_enabled", e.target.checked)}
                      />
                      SMS Opt-In
                    </label>
                    <div className="ops-feedback ops-feedback-warn" style={{ marginTop: "10px" }}>
                      {prefs.external_dispatch_note ||
                        "External Dispatch Channels: Email, SMS, and Mobile Push are NOT_CONFIGURED until credentials are supplied."}
                    </div>
                  </div>
                )}

                {capabilities && (
                  <div style={{ marginTop: "10px", fontSize: "12px" }}>
                    <strong>Channel Adapters:</strong>{" "}
                    {Object.entries(capabilities)
                      .map(([ch, info]) => `${ch}: ${info.status}`)
                      .join(" • ")}
                  </div>
                )}

                {canTestDispatch && (
                  <button
                    type="button"
                    className="btn-ops-secondary"
                    style={{ marginTop: "10px" }}
                    onClick={handleTestDispatch}
                  >
                    Run Safe Diagnostic Notification Dispatch
                  </button>
                )}

                {deliveries.length > 0 && (
                  <div className="ops-history-block" style={{ marginTop: "14px" }}>
                    <h5>Recent Delivery Ledger ({deliveries.length})</h5>
                    <ul className="ops-timeline">
                      {deliveries.slice(0, 8).map((dlv) => (
                        <li key={dlv.delivery_id}>
                          <div className="ops-timeline-top">
                            <strong>
                              {dlv.channel} — {dlv.status}
                            </strong>
                            <span>{dlv.updated_at}</span>
                          </div>
                          <div className="ops-timeline-meta">
                            Attempts: {dlv.attempts}/{dlv.max_attempts}
                          </div>
                          <div className="ops-timeline-note">
                            {dlv.provider_response}
                            {dlv.last_error ? ` (${dlv.last_error})` : ""}
                          </div>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
