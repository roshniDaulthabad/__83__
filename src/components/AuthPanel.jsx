import { useState } from "react";
import { API_BASE } from "../authClient";
import KAVACHLogo from "./KAVACHLogo";

export default function AuthPanel({
  sessionNotice,
  onAuthenticated,
  theme = "light",
  onToggleTheme,
}) {
  const [mode, setMode] = useState("login");
  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);

  const [fullName, setFullName] = useState("");
  const [username, setUsername] = useState("");
  const [email, setEmail] = useState("");
  const [regPassword, setRegPassword] = useState("");
  const [showRegPassword, setShowRegPassword] = useState(false);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [successMsg, setSuccessMsg] = useState("");

  const handleLogin = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    setError("");
    setSuccessMsg("");
    try {
      const resp = await fetch(`${API_BASE}/api/auth/login`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ identifier, password }),
      });
      const data = await resp.json();
      if (!resp.ok || !data?.success) {
        throw new Error(data?.error || `HTTP ${resp.status}`);
      }
      setPassword("");
      onAuthenticated(data);
    } catch (err) {
      setError(err?.message || "Unable to sign in.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleRegister = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    setError("");
    setSuccessMsg("");
    try {
      const resp = await fetch(`${API_BASE}/api/auth/register`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          full_name: fullName,
          username,
          email,
          password: regPassword,
        }),
      });
      const data = await resp.json();
      if (!resp.ok || !data?.success) {
        throw new Error(data?.error || `HTTP ${resp.status}`);
      }
      setFullName("");
      setUsername("");
      setEmail("");
      setRegPassword("");
      setMode("login");
      setSuccessMsg(
        `Responder account '${data.user.username}' created (${data.user.role}). You may now sign in.`
      );
    } catch (err) {
      setError(err?.message || "Registration failed.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="auth-shell">
      <div className="auth-theme-bar">
        <button
          type="button"
          className="theme-toggle-btn"
          onClick={onToggleTheme}
          aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}
          aria-pressed={theme === "dark"}
          title={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}
          data-testid="auth-theme-toggle-btn"
        >
          <span className="theme-toggle-icon" aria-hidden="true">
            {theme === "dark" ? "☀" : "☾"}
          </span>
          <span className="theme-toggle-label">
            {theme === "dark" ? "Light Mode" : "Dark Mode"}
          </span>
        </button>
      </div>
      <div className="auth-container">
        <div className="auth-hero-panel">
          <div className="auth-logo-wrap">
            <KAVACHLogo variant={theme === "dark" ? "white" : "color"} height={64} />
          </div>
          <div className="auth-taglines">
            <p className="auth-primary-tagline">
              ONE NATION. ONE VIEW. COORDINATED RESPONSE.
            </p>
            <p className="auth-supporting-tagline">
              Understand Risk. Prepare Early. Coordinate Action.
            </p>
          </div>
          <div className="auth-coverage-strip">
            <span>All-India Multi-Hazard Coverage</span>
            <span>9 Tracked Hazards • Verified Attribution</span>
          </div>
        </div>

        <div className="auth-card">
          <div className="auth-card-header">
            <h2>{mode === "login" ? "Operational Sign In" : "Register Field Responder"}</h2>
            <p>
              Authorized portal for Disaster Management Officers, Department Officers, and Field Responders.
            </p>
          </div>

          {sessionNotice && <div className="ops-feedback ops-feedback-err">{sessionNotice}</div>}
          {successMsg && <div className="ops-feedback ops-feedback-ok">{successMsg}</div>}
          {error && <div className="ops-feedback ops-feedback-err">{error}</div>}

          <div className="auth-tabs">
            <button
              type="button"
              className={mode === "login" ? "auth-tab active" : "auth-tab"}
              onClick={() => {
                setMode("login");
                setError("");
              }}
            >
              Sign In
            </button>
            <button
              type="button"
              className={mode === "register" ? "auth-tab active" : "auth-tab"}
              onClick={() => {
                setMode("register");
                setError("");
              }}
            >
              Register Responder
            </button>
          </div>

          {mode === "login" ? (
            <form className="auth-form" onSubmit={handleLogin}>
              <label>
                <span>Username or Email</span>
                <input
                  type="text"
                  className="ops-input"
                  value={identifier}
                  onChange={(e) => setIdentifier(e.target.value)}
                  autoComplete="username"
                  placeholder="Enter username or official email"
                  required
                />
              </label>
              <label>
                <span>Password</span>
                <div className="password-field-wrap">
                  <input
                    type={showPassword ? "text" : "password"}
                    className="ops-input"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    autoComplete="current-password"
                    placeholder="Enter password"
                    required
                  />
                  <button
                    type="button"
                    className="password-toggle-btn"
                    onClick={() => setShowPassword((prev) => !prev)}
                    aria-label={showPassword ? "Hide password" : "Show password"}
                  >
                    {showPassword ? "Hide" : "Show"}
                  </button>
                </div>
              </label>
              <button type="submit" className="btn-ops-primary auth-submit-btn" disabled={submitting}>
                {submitting ? "Verifying credentials..." : "Sign In to KAVACH"}
              </button>
            </form>
          ) : (
            <form className="auth-form" onSubmit={handleRegister}>
              <div className="ops-disclaimer-box">
                Public registration creates a <strong>FIELD_RESPONDER</strong> account only.
                Department Officer and Administrator credentials must be provisioned by an administrator.
              </div>
              <label>
                <span>Full Name</span>
                <input
                  type="text"
                  className="ops-input"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  required
                />
              </label>
              <label>
                <span>Username</span>
                <input
                  type="text"
                  className="ops-input"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="lowercase letters, digits, ., _, -"
                  required
                />
              </label>
              <label>
                <span>Official Email</span>
                <input
                  type="email"
                  className="ops-input"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  required
                />
              </label>
              <label>
                <span>Password (min 8 chars)</span>
                <div className="password-field-wrap">
                  <input
                    type={showRegPassword ? "text" : "password"}
                    className="ops-input"
                    value={regPassword}
                    onChange={(e) => setRegPassword(e.target.value)}
                    minLength={8}
                    required
                  />
                  <button
                    type="button"
                    className="password-toggle-btn"
                    onClick={() => setShowRegPassword((prev) => !prev)}
                    aria-label={showRegPassword ? "Hide password" : "Show password"}
                  >
                    {showRegPassword ? "Hide" : "Show"}
                  </button>
                </div>
              </label>
              <button type="submit" className="btn-ops-primary auth-submit-btn" disabled={submitting}>
                {submitting ? "Creating account..." : "Create Responder Account"}
              </button>
            </form>
          )}

          <div className="auth-security-note">
            Short-lived access tokens are retained in memory only; session rotation uses HttpOnly
            cookies with CSRF protection.
          </div>
        </div>
      </div>
    </div>
  );
}
