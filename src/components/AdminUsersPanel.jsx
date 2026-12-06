import { useCallback, useEffect, useState } from "react";
import { authorizedFetch } from "../authClient";

const ROLES = [
  "ADMIN",
  "DISASTER_MANAGEMENT_OFFICER",
  "DEPARTMENT_OFFICER",
  "FIELD_RESPONDER",
];

const STATUSES = ["ACTIVE", "DISABLED"];

export default function AdminUsersPanel({ session, currentUser, sessionCallbacks }) {
  const [users, setUsers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);

  const [searchQuery, setSearchQuery] = useState("");
  const [roleFilter, setRoleFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");

  const [fullName, setFullName] = useState("");
  const [username, setUsername] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState("DISASTER_MANAGEMENT_OFFICER");
  const [department, setDepartment] = useState("");
  const [creating, setCreating] = useState(false);
  const [actionMsg, setActionMsg] = useState("");
  const [actionErr, setActionErr] = useState("");

  const [roleDrafts, setRoleDrafts] = useState({});
  const [deptDrafts, setDeptDrafts] = useState({});

  const buildUsersQuery = useCallback(() => {
    const params = new URLSearchParams();
    if (searchQuery.trim()) params.set("q", searchQuery.trim());
    if (roleFilter) params.set("role", roleFilter);
    if (statusFilter) params.set("status", statusFilter);
    const qs = params.toString();
    return `/api/admin/users${qs ? `?${qs}` : ""}`;
  }, [searchQuery, roleFilter, statusFilter]);

  useEffect(() => {
    let cancelled = false;
    authorizedFetch(buildUsersQuery(), {}, session, sessionCallbacks)
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data.users || [];
      })
      .then((list) => {
        if (!cancelled) {
          setUsers(list);
          setError("");
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || "Unable to load users.");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [buildUsersQuery, refreshTick, session, sessionCallbacks]);

  const handleCreateUser = async (e) => {
    e.preventDefault();
    setCreating(true);
    setActionMsg("");
    setActionErr("");
    try {
      const resp = await authorizedFetch(
        "/api/admin/users",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            full_name: fullName,
            username,
            email,
            password,
            role,
            department: department.trim() || null,
          }),
        },
        session,
        sessionCallbacks
      );
      const data = await resp.json();
      if (!resp.ok || !data?.success) {
        throw new Error(data?.error || `HTTP ${resp.status}`);
      }
      setFullName("");
      setUsername("");
      setEmail("");
      setPassword("");
      setDepartment("");
      setActionMsg(`Created user ${data.user.username} (${data.user.role}).`);
      setRefreshTick((t) => t + 1);
    } catch (err) {
      setActionErr(err?.message || "Unable to create user.");
    } finally {
      setCreating(false);
    }
  };

  const handleUpdateRole = async (user) => {
    setActionMsg("");
    setActionErr("");
    const targetRole = roleDrafts[user.user_id] ?? user.role;
    const targetDept = deptDrafts[user.user_id] ?? (user.department || "");
    try {
      const resp = await authorizedFetch(
        `/api/admin/users/${encodeURIComponent(user.user_id)}/role`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            role: targetRole,
            department: targetDept.trim() || null,
          }),
        },
        session,
        sessionCallbacks
      );
      const data = await resp.json();
      if (!resp.ok || !data?.success) {
        throw new Error(data?.error || `HTTP ${resp.status}`);
      }
      setActionMsg(`Updated ${data.user.username} to role ${data.user.role}.`);
      setRefreshTick((t) => t + 1);
    } catch (err) {
      setActionErr(err?.message || "Failed to update role.");
    }
  };

  const handleToggleStatus = async (user) => {
    setActionMsg("");
    setActionErr("");
    const action = user.status === "ACTIVE" ? "disable" : "enable";
    try {
      const resp = await authorizedFetch(
        `/api/admin/users/${encodeURIComponent(user.user_id)}/${action}`,
        { method: "POST" },
        session,
        sessionCallbacks
      );
      const data = await resp.json();
      if (!resp.ok || !data?.success) {
        throw new Error(data?.error || `HTTP ${resp.status}`);
      }
      setActionMsg(`User ${data.user.username} is now ${data.user.status}.`);
      setRefreshTick((t) => t + 1);
    } catch (err) {
      setActionErr(err?.message || `Failed to ${action} user.`);
    }
  };

  const resetFilters = () => {
    setSearchQuery("");
    setRoleFilter("");
    setStatusFilter("");
  };

  return (
    <section id="admin-users" className="dashboard-section">
      <div className="section-divider">
        <span>06</span>
        <strong>ADMIN USER MANAGEMENT</strong>
      </div>

      <div className="card ops-card">
        <div className="card-header-with-badge">
          <div>
            <h3>USER ACCOUNTS &amp; ROLE-BASED ACCESS CONTROL</h3>
            <span className="card-subheading">
              ADMIN only • Backend enforces last-admin protection and self-change prevention
            </span>
          </div>
          <span className="command-badge">ADMINISTRATION</span>
        </div>

        <form className="ops-create-form" onSubmit={handleCreateUser}>
          <h5>Create User Account</h5>
          <div className="ops-form-grid">
            <input
              type="text"
              className="ops-input"
              placeholder="Full name"
              aria-label="New user full name"
              value={fullName}
              onChange={(e) => setFullName(e.target.value)}
              required
            />
            <input
              type="text"
              className="ops-input"
              placeholder="Username (lowercase)"
              aria-label="New username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              required
            />
            <input
              type="email"
              className="ops-input"
              placeholder="Email address"
              aria-label="New user email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
            />
            <select
              className="ops-select"
              value={role}
              onChange={(e) => setRole(e.target.value)}
              aria-label="New user role"
            >
              {ROLES.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
            <input
              type="text"
              className="ops-input"
              placeholder="Department (for DEPARTMENT_OFFICER)"
              aria-label="New user department"
              value={department}
              onChange={(e) => setDepartment(e.target.value)}
            />
            <input
              type="password"
              className="ops-input"
              placeholder="Initial password (min 8 chars)"
              aria-label="New user initial password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              minLength={8}
              required
            />
          </div>
          <button type="submit" className="btn-ops-primary" disabled={creating}>
            {creating ? "Creating..." : "Create User"}
          </button>
          {actionMsg && <div className="ops-feedback ops-feedback-ok">{actionMsg}</div>}
          {actionErr && <div className="ops-feedback ops-feedback-err">{actionErr}</div>}
        </form>

        <div className="ops-filter-bar">
          <input
            type="text"
            className="ops-input"
            placeholder="Search name, username, email, ID, or department..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            aria-label="Search users"
          />
          <select
            className="ops-select"
            value={roleFilter}
            onChange={(e) => setRoleFilter(e.target.value)}
            aria-label="Filter users by role"
          >
            <option value="">All Roles</option>
            {ROLES.map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </select>
          <select
            className="ops-select"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            aria-label="Filter users by status"
          >
            <option value="">All Statuses</option>
            {STATUSES.map((st) => (
              <option key={st} value={st}>
                {st}
              </option>
            ))}
          </select>
          <button type="button" className="btn-ops-secondary" onClick={resetFilters}>
            Reset
          </button>
        </div>

        {loading && <div className="ops-state-box">Loading user accounts...</div>}
        {!loading && error && <div className="ops-state-box ops-state-error">{error}</div>}
        {!loading && !error && users.length === 0 && (
          <div className="ops-state-box">
            No user accounts match the selected filters. Adjust or reset filters to view users.
          </div>
        )}
        {!loading && !error && users.length > 0 && (
          <div className="admin-users-table-wrap">
            <table className="admin-users-table">
              <thead>
                <tr>
                  <th>User</th>
                  <th>Email</th>
                  <th>Role</th>
                  <th>Department</th>
                  <th>Status</th>
                  <th>Last Login</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {users.map((u) => {
                  const isSelf = u.user_id === currentUser.user_id;
                  const draftRole = roleDrafts[u.user_id] ?? u.role;
                  const draftDept = deptDrafts[u.user_id] ?? (u.department || "");
                  return (
                    <tr key={u.user_id}>
                      <td>
                        <strong>{u.full_name}</strong>
                        <div className="ops-muted">
                          {u.username} • {u.user_id}
                        </div>
                      </td>
                      <td>{u.email}</td>
                      <td>
                        <select
                          className="ops-select"
                          value={draftRole}
                          disabled={isSelf}
                          onChange={(e) =>
                            setRoleDrafts((prev) => ({ ...prev, [u.user_id]: e.target.value }))
                          }
                          aria-label={`Role for ${u.username}`}
                        >
                          {ROLES.map((r) => (
                            <option key={r} value={r}>
                              {r}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td>
                        <input
                          type="text"
                          className="ops-input"
                          value={draftDept}
                          disabled={isSelf}
                          placeholder="None"
                          aria-label={`Department for ${u.username}`}
                          onChange={(e) =>
                            setDeptDrafts((prev) => ({ ...prev, [u.user_id]: e.target.value }))
                          }
                        />
                      </td>
                      <td>
                        <span
                          className={
                            u.status === "ACTIVE" ? "sev-pill sev-low" : "sev-pill sev-critical"
                          }
                        >
                          {u.status}
                        </span>
                      </td>
                      <td className="ops-muted">{u.last_login_at || "Never"}</td>
                      <td>
                        <div className="ops-action-buttons">
                          <button
                            type="button"
                            className="btn-ops-secondary"
                            disabled={isSelf}
                            onClick={() => handleUpdateRole(u)}
                          >
                            Save Role
                          </button>
                          <button
                            type="button"
                            className={
                              u.status === "ACTIVE" ? "btn-ops-danger" : "btn-ops-primary"
                            }
                            disabled={isSelf}
                            onClick={() => handleToggleStatus(u)}
                          >
                            {u.status === "ACTIVE" ? "Disable" : "Enable"}
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
