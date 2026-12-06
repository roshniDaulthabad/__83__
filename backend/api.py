from datetime import datetime
from flask import Flask, g, jsonify, request
from flask_cors import CORS
import logging
import math
import os
import pandas as pd
import requests
import secrets
from zoneinfo import ZoneInfo

logging.basicConfig(
    level=os.getenv("AAROH_LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

try:
    from .inference_utils import load_temperature_model, prepare_5day_ml_input
    from .forecast_3day_pipeline import generate_3day_heat_forecast, load_3day_model_bundle
    from .auth_service import (
        AuthConfig,
        LoginRateLimiter,
        REFRESH_COOKIE_NAME,
        clear_auth_cookies,
        decode_and_verify_jwt,
        issue_access_token,
        issue_refresh_token,
        make_auth_decorators,
        set_auth_cookies,
        verify_csrf_for_cookie_request,
    )
    from .operations_repository import (
        ALLOWED_INCIDENT_TRANSITIONS,
        ALERT_STATUSES,
        AuthenticationError,
        ConflictError,
        ForbiddenError,
        HAZARD_CATEGORIES,
        INCIDENT_STATUSES,
        NotFoundError,
        OFFICER_REVIEW_STATUSES,
        PROGRESS_UPDATE_TYPES,
        REVIEW_ACTIONS,
        SEVERITY_LEVELS,
        SQLiteOperationsRepository,
        USER_ROLES,
        ValidationError,
        WORKFLOW_DISCLAIMER,
    )
    from .platform_repository import PlatformRepository
    from .routes_platform import create_platform_blueprint, resolve_monitoring_location
    from .scheduler import IngestionScheduler, should_start_scheduler
except ImportError:
    from inference_utils import load_temperature_model, prepare_5day_ml_input
    from forecast_3day_pipeline import generate_3day_heat_forecast, load_3day_model_bundle
    from auth_service import (
        AuthConfig,
        LoginRateLimiter,
        REFRESH_COOKIE_NAME,
        clear_auth_cookies,
        decode_and_verify_jwt,
        issue_access_token,
        issue_refresh_token,
        make_auth_decorators,
        set_auth_cookies,
        verify_csrf_for_cookie_request,
    )
    from operations_repository import (
        ALLOWED_INCIDENT_TRANSITIONS,
        ALERT_STATUSES,
        AuthenticationError,
        ConflictError,
        ForbiddenError,
        HAZARD_CATEGORIES,
        INCIDENT_STATUSES,
        NotFoundError,
        OFFICER_REVIEW_STATUSES,
        PROGRESS_UPDATE_TYPES,
        REVIEW_ACTIONS,
        SEVERITY_LEVELS,
        SQLiteOperationsRepository,
        USER_ROLES,
        ValidationError,
        WORKFLOW_DISCLAIMER,
    )
    from platform_repository import PlatformRepository
    from routes_platform import create_platform_blueprint, resolve_monitoring_location
    from scheduler import IngestionScheduler, should_start_scheduler

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
AUTH_CONFIG = AuthConfig()
CORS(
    app,
    origins=AUTH_CONFIG.cors_origins,
    supports_credentials=True,
    allow_headers=["Content-Type", "Authorization", "X-CSRF-Token"],
    methods=["GET", "POST", "PATCH", "OPTIONS"],
)

latitude = 17.4547
longitude = 78.6611

# Load the trained models, operations repository, scheduler, and rate limiter once at startup.
MODEL, MODEL_COMPATIBILITY = load_temperature_model()
MODEL_3DAY_BUNDLE = load_3day_model_bundle()
OPS_REPO = SQLiteOperationsRepository()
PLATFORM_REPO = PlatformRepository(OPS_REPO)
LOGIN_LIMITER = LoginRateLimiter()
SCHEDULER = IngestionScheduler(
    lambda: PLATFORM_REPO,
    tick_seconds=float(os.getenv("AAROH_SCHEDULER_TICK_SECONDS", "30")),
)
require_auth, require_roles = make_auth_decorators(lambda: OPS_REPO, lambda: AUTH_CONFIG)
app.register_blueprint(
    create_platform_blueprint(
        plat_repo=lambda: PLATFORM_REPO,
        require_auth=require_auth,
        require_roles=require_roles,
        scheduler_getter=lambda: SCHEDULER,
    )
)
if should_start_scheduler(app):
    SCHEDULER.start()


@app.route("/api/heat-risk", methods=["GET"])
def heat_risk():
    state_arg = request.args.get("state") or None
    district_arg = request.args.get("district") or None
    loc_arg = request.args.get("location_id") or None
    try:
        loc = resolve_monitoring_location(
            loc_arg,
            state=state_arg,
            district=district_arg,
            repo=PLATFORM_REPO,
        )
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400

    req_lat = latitude if loc["location_id"] == "yamnampet-tg" else loc["latitude"]
    req_lon = longitude if loc["location_id"] == "yamnampet-tg" else loc["longitude"]

    url = "https://api.open-meteo.com/v1/forecast"

    params = {
        "latitude": req_lat,
        "longitude": req_lon,
        "current": [
            "temperature_2m",
            "relative_humidity_2m",
            "wind_speed_10m",
            "shortwave_radiation"
        ],
        "hourly": [
            "temperature_2m",
            "relative_humidity_2m",
            "wind_speed_10m",
            "shortwave_radiation"
        ],
        "past_days": 6,
        "forecast_days": 2,
        "timezone": "Asia/Kolkata"
    }

    try:
        response = requests.get(url, params=params, timeout=15)
        response.raise_for_status()
    except requests.RequestException as exc:
        return jsonify({
            "success": False,
            "error": f"Failed to retrieve weather data from Open-Meteo: {exc}",
        }), 502

    data = response.json()

    # ==========================================
    # CURRENT CONDITIONS
    # ==========================================

    current = data["current"]

    current_temperature = float(
        current["temperature_2m"]
    )

    current_humidity = float(
        current["relative_humidity_2m"]
    )

    current_wind = float(
        current["wind_speed_10m"]
    )

    current_solar = float(
        current["shortwave_radiation"]
    )

    current_time = current["time"]

    # ==========================================
    # CURRENT WBGT
    # ==========================================

    current_tnwb = (
        current_temperature * math.atan(
            0.151977 * math.sqrt(
                current_humidity + 8.313659
            )
        )
        + math.atan(
            current_temperature + current_humidity
        )
        - math.atan(
            current_humidity - 1.676331
        )
        + 0.00391838
        * current_humidity ** 1.5
        * math.atan(
            0.023101 * current_humidity
        )
        - 4.686035
    )

    current_globe_temperature = (
        current_temperature
        + (0.018 * current_solar)
        - (0.3 * current_wind)
    )

    current_wbgt = (
        0.7 * current_tnwb
        + 0.2 * current_globe_temperature
        + 0.1 * current_temperature
    )

    if current_wbgt < 27:
        current_risk = "LOW"
    elif current_wbgt < 29:
        current_risk = "MODERATE"
    elif current_wbgt < 31:
        current_risk = "HIGH"
    else:
        current_risk = "EXTREME"

    # ==========================================
    # PREPARE 5-DAY ML INPUT
    # ==========================================

    hourly = pd.DataFrame(data["hourly"])

    hourly["time"] = pd.to_datetime(
        hourly["time"]
    )

    hourly["date"] = hourly["time"].dt.date

    today = pd.Timestamp.now(
        tz="Asia/Kolkata"
    ).date()

    model_validated = PLATFORM_REPO.is_model_validated_for_location(
        "MOD-HW-1D-RF",
        loc["location_id"],
    )
    predicted_temperature = None
    if model_validated:
        try:
            X, _ = prepare_5day_ml_input(
                hourly,
                model=MODEL,
                timezone="Asia/Kolkata",
                today_date=today,
            )
        except ValueError as exc:
            return jsonify({
                "success": False,
                "error": str(exc)
            }), 500

        predicted_temperature = float(
            MODEL.predict(X)[0]
        )

    # ==========================================
    # TOMORROW FORECAST
    # ==========================================

    tomorrow = today + pd.Timedelta(
        days=1
    )

    tomorrow_data = hourly[
        hourly["date"] == tomorrow
    ].copy()

    if tomorrow_data.empty:
        return jsonify({
            "success": False,
            "error": "Tomorrow forecast not available."
        }), 500

    peak = tomorrow_data.loc[
        tomorrow_data["temperature_2m"].idxmax()
    ]

    tomorrow_temperature = float(
        peak["temperature_2m"]
    )

    tomorrow_humidity = float(
        peak["relative_humidity_2m"]
    )

    tomorrow_wind = float(
        peak["wind_speed_10m"]
    )

    tomorrow_solar = float(
        peak["shortwave_radiation"]
    )

    # ==========================================
    # TOMORROW THERMAL STRESS
    # ==========================================

    tnwb = (
        tomorrow_temperature * math.atan(
            0.151977 * math.sqrt(
                tomorrow_humidity + 8.313659
            )
        )
        + math.atan(
            tomorrow_temperature
            + tomorrow_humidity
        )
        - math.atan(
            tomorrow_humidity - 1.676331
        )
        + 0.00391838
        * tomorrow_humidity ** 1.5
        * math.atan(
            0.023101 * tomorrow_humidity
        )
        - 4.686035
    )

    globe_temperature = (
        tomorrow_temperature
        + (0.018 * tomorrow_solar)
        - (0.3 * tomorrow_wind)
    )

    wbgt = (
        0.7 * tnwb
        + 0.2 * globe_temperature
        + 0.1 * tomorrow_temperature
    )

    if wbgt < 27:
        risk = "LOW"
    elif wbgt < 29:
        risk = "MODERATE"
    elif wbgt < 31:
        risk = "HIGH"
    else:
        risk = "EXTREME"

    # ==========================================
    # FINAL JSON RESPONSE
    # ==========================================

    retrieved_at = datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds")
    observed_at = (
        str(current_time)
        if str(current_time).endswith("+05:30")
        else (f"{current_time}:00+05:30" if len(str(current_time)) == 16 else str(current_time))
    )
    wbgt_method = (
        "Estimated using Stull (2011) Tnwb + empirical solar/wind Tg from Open-Meteo 2m/10m NWP variables "
        "(not a physical wet-bulb globe thermometer reading)"
    )

    if model_validated and predicted_temperature is not None:
        prediction_payload = {
            "date": str(tomorrow),
            "temperature": round(predicted_temperature, 2),
            "status": "DEPLOYED_LOCAL_ONLY",
            "model_validated": True,
            "model_id": "MOD-HW-1D-RF",
            "coverage_scope": "Yamnampet, Ghatkesar, Medchal-Malkajgiri, Telangana",
        }
    else:
        prediction_payload = {
            "date": str(tomorrow),
            "temperature": None,
            "openmeteo_nwp_temperature": round(tomorrow_temperature, 2),
            "status": "OUTSIDE_MODEL_COVERAGE",
            "model_validated": False,
            "model_id": "MOD-HW-1D-RF",
            "reason": (
                f"Yamnampet 1-day Random Forest model is validated strictly for "
                f"Yamnampet (Medchal-Malkajgiri) and is blocked for {loc['name']}."
            ),
        }

    return jsonify({

        "success": True,

        "location": {
            "location_id": loc["location_id"],
            "name": loc["name"],
            "state": loc["state"],
            "district": loc["district"],
            "latitude": req_lat,
            "longitude": req_lon,
            "precision": loc.get("precision", "COORDINATE" if model_validated else "DISTRICT_CENTROID"),
            "model_location_match": model_validated,
            "model_coverage_validated": model_validated,
            "calibration_note": loc["calibration_note"],
            "data_provenance": {
                "source_name": "Open-Meteo Gridded Meteorological Forecast & Recent Analysis",
                "data_classification": "LIVE",
                "observed_at": observed_at,
                "retrieved_at": retrieved_at,
                "timezone": "Asia/Kolkata",
                "wbgt_method": wbgt_method,
                "wbgt_is_measured": False,
            },
        },

        "current": {
            "time": current_time,
            "observed_at": observed_at,
            "retrieved_at": retrieved_at,
            "temperature": round(
                current_temperature,
                2
            ),
            "humidity": round(
                current_humidity,
                2
            ),
            "wind": round(
                current_wind,
                2
            ),
            "solar_radiation": round(
                current_solar,
                2
            ),
            "wbgt": round(
                current_wbgt,
                2
            ),
            "wbgt_is_measured": False,
            "wbgt_method": wbgt_method,
            "risk": current_risk
        },

        "prediction": prediction_payload,

        "forecast": {
            "peak_time": str(
                peak["time"]
            ),
            "temperature": round(
                tomorrow_temperature,
                2
            ),
            "humidity": round(
                tomorrow_humidity,
                2
            ),
            "wind": round(
                tomorrow_wind,
                2
            ),
            "solar_radiation": round(
                tomorrow_solar,
                2
            )
        },

        "thermal_stress": {
            "natural_wet_bulb": round(
                tnwb,
                2
            ),
            "globe_temperature": round(
                globe_temperature,
                2
            ),
            "wbgt": round(
                wbgt,
                2
            ),
            "wbgt_is_measured": False,
            "wbgt_method": wbgt_method,
            "risk": risk
        }
    })


@app.route("/api/heat-forecast", methods=["GET"])
def heat_forecast():
    """Return 3-day heatwave temperature predictions, Open-Meteo forecasts, and peak WBGT."""
    state_arg = request.args.get("state") or None
    district_arg = request.args.get("district") or None
    loc_arg = request.args.get("location_id") or None
    try:
        loc = resolve_monitoring_location(
            loc_arg,
            state=state_arg,
            district=district_arg,
            repo=PLATFORM_REPO,
        )
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400

    req_lat = latitude if loc["location_id"] == "yamnampet-tg" else loc["latitude"]
    req_lon = longitude if loc["location_id"] == "yamnampet-tg" else loc["longitude"]
    validated_3d = PLATFORM_REPO.is_model_validated_for_location(
        "MOD-HW-3D-RIDGE",
        loc["location_id"],
    )
    try:
        payload = generate_3day_heat_forecast(
            model_bundle=MODEL_3DAY_BUNDLE if validated_3d else None,
            latitude=req_lat,
            longitude=req_lon,
            location_name=loc["name"],
            timeout=15,
        )
        if isinstance(payload, dict) and isinstance(payload.get("location"), dict):
            payload["location"]["location_id"] = loc["location_id"]
            payload["location"]["state"] = loc["state"]
            payload["location"]["district"] = loc["district"]
            payload["location"]["precision"] = loc.get("precision", "COORDINATE" if validated_3d else "DISTRICT_CENTROID")
            payload["location"]["model_location_match"] = validated_3d
            payload["location"]["model_coverage_validated"] = validated_3d
            payload["location"]["calibration_note"] = loc["calibration_note"]
        if isinstance(payload, dict):
            payload["model_coverage"] = {
                "model_id": "MOD-HW-3D-RIDGE",
                "model_validated": validated_3d,
                "ml_model_applied": validated_3d,
                "status": "DEPLOYED_LOCAL_ONLY" if validated_3d else "OUTSIDE_MODEL_COVERAGE",
                "reason": (
                    "Validated chronologically on Yamnampet (2025-2026) data."
                    if validated_3d
                    else f"Yamnampet 3-day Hybrid RidgeCV is blocked for {loc['name']}; showing Open-Meteo raw NWP forecast."
                ),
            }
            payload["wbgt_is_measured"] = False
            payload["wbgt_method"] = (
                "Estimated using Stull (2011) Tnwb + empirical solar/wind Tg from Open-Meteo hourly forecast"
            )
        return jsonify(payload)
    except requests.RequestException as exc:
        return jsonify({
            "success": False,
            "error": f"Failed to retrieve weather data from Open-Meteo: {exc}",
        }), 502
    except ValueError as exc:
        return jsonify({
            "success": False,
            "error": str(exc),
        }), 500


# ==========================================
# AUTHENTICATION & SESSION APIS
# ==========================================


@app.route("/api/auth/register", methods=["POST"])
def auth_register():
    """Public self-registration: always creates a FIELD_RESPONDER account."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"success": False, "error": "JSON request body is required."}), 400

    try:
        user = OPS_REPO.create_user(
            full_name=body.get("full_name"),
            username=body.get("username"),
            email=body.get("email"),
            password=body.get("password"),
            role=body.get("role", "FIELD_RESPONDER"),
            department=body.get("department"),
            status="ACTIVE",
            allow_privileged=False,
        )
        return jsonify({"success": True, "user": user}), 201
    except ForbiddenError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except ConflictError as exc:
        return jsonify({"success": False, "error": str(exc)}), 409


@app.route("/api/auth/login", methods=["POST"])
def auth_login():
    """Authenticate credentials, return access JWT in body, and set HttpOnly refresh + CSRF cookies."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"success": False, "error": "JSON request body is required."}), 400

    identifier = body.get("username") or body.get("email") or body.get("identifier") or ""
    password = body.get("password") or ""
    if not isinstance(identifier, str) or not isinstance(password, str) or not identifier.strip() or not password:
        return jsonify({"success": False, "error": "Username/email and password are required."}), 400

    client_ip = request.remote_addr or "unknown"
    ip_key = f"ip:{client_ip}"
    id_key = f"id:{identifier.strip().lower()}"

    if LOGIN_LIMITER.is_limited(ip_key) or LOGIN_LIMITER.is_limited(id_key):
        return jsonify({
            "success": False,
            "error": "Too many failed login attempts. Please try again later.",
        }), 429

    user = OPS_REPO.authenticate_user(identifier, password)
    if user is None:
        LOGIN_LIMITER.record_failure(ip_key)
        LOGIN_LIMITER.record_failure(id_key)
        return jsonify({"success": False, "error": "Invalid credentials."}), 401

    LOGIN_LIMITER.reset(id_key)
    access_token = issue_access_token(user, AUTH_CONFIG)
    raw_refresh, token_id, exp_iso = issue_refresh_token(user, AUTH_CONFIG)
    OPS_REPO.store_refresh_token(token_id, user["user_id"], raw_refresh, exp_iso)
    csrf_token = secrets.token_urlsafe(32)

    resp = jsonify({
        "success": True,
        "token_type": "Bearer",
        "access_token": access_token,
        "expires_in": AUTH_CONFIG.access_token_minutes * 60,
        "csrf_token": csrf_token,
        "user": user,
    })
    set_auth_cookies(resp, raw_refresh, csrf_token, AUTH_CONFIG)
    return resp


@app.route("/api/auth/refresh", methods=["POST"])
def auth_refresh():
    """Rotate HttpOnly refresh cookie after CSRF validation and issue a fresh access JWT."""
    try:
        verify_csrf_for_cookie_request(AUTH_CONFIG)
    except ForbiddenError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403

    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME, "")
    if not raw_refresh:
        return jsonify({"success": False, "error": "Refresh token cookie is missing."}), 401

    try:
        claims = decode_and_verify_jwt(raw_refresh, "refresh", AUTH_CONFIG)
        dummy_user = {"user_id": claims["sub"]}
        new_raw_refresh, new_token_id, new_exp_iso = issue_refresh_token(dummy_user, AUTH_CONFIG)
        user = OPS_REPO.rotate_refresh_token(
            old_token_id=claims["jti"],
            old_raw_token=raw_refresh,
            new_token_id=new_token_id,
            new_raw_token=new_raw_refresh,
            new_expires_at=new_exp_iso,
        )
    except AuthenticationError as exc:
        resp = jsonify({"success": False, "error": str(exc)})
        clear_auth_cookies(resp, AUTH_CONFIG)
        return resp, 401

    access_token = issue_access_token(user, AUTH_CONFIG)
    csrf_token = secrets.token_urlsafe(32)
    resp = jsonify({
        "success": True,
        "token_type": "Bearer",
        "access_token": access_token,
        "expires_in": AUTH_CONFIG.access_token_minutes * 60,
        "csrf_token": csrf_token,
        "user": user,
    })
    set_auth_cookies(resp, new_raw_refresh, csrf_token, AUTH_CONFIG)
    return resp


@app.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    """Validate CSRF, revoke the current refresh token, and clear cookies."""
    try:
        verify_csrf_for_cookie_request(AUTH_CONFIG)
    except ForbiddenError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403

    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME, "")
    if raw_refresh:
        try:
            claims = decode_and_verify_jwt(raw_refresh, "refresh", AUTH_CONFIG)
            OPS_REPO.revoke_refresh_token(claims["jti"])
        except AuthenticationError:
            pass

    resp = jsonify({"success": True, "message": "Logged out."})
    clear_auth_cookies(resp, AUTH_CONFIG)
    return resp


@app.route("/api/auth/me", methods=["GET"])
@require_auth
def auth_me():
    """Return the authenticated user's profile derived from JWT + live database row."""
    return jsonify({"success": True, "user": g.current_user})


# ==========================================
# ADMIN USER MANAGEMENT APIS (ADMIN ONLY)
# ==========================================


@app.route("/api/admin/users", methods=["GET", "POST"])
@require_roles("ADMIN")
def admin_users():
    """List/filter users or create an account with an assigned role (ADMIN only)."""
    if request.method == "GET":
        try:
            users = OPS_REPO.list_users(
                role=request.args.get("role") or None,
                status=request.args.get("status") or None,
                query=request.args.get("q") or None,
            )
            return jsonify({
                "success": True,
                "count": len(users),
                "roles": list(USER_ROLES),
                "users": users,
            })
        except ValidationError as exc:
            return jsonify({"success": False, "error": str(exc)}), 400

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"success": False, "error": "JSON request body is required."}), 400

    try:
        created = OPS_REPO.create_user(
            full_name=body.get("full_name"),
            username=body.get("username"),
            email=body.get("email"),
            password=body.get("password"),
            role=body.get("role", "FIELD_RESPONDER"),
            department=body.get("department"),
            status=body.get("status", "ACTIVE"),
            allow_privileged=True,
        )
        return jsonify({"success": True, "user": created}), 201
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except ConflictError as exc:
        return jsonify({"success": False, "error": str(exc)}), 409


@app.route("/api/admin/users/<user_id>", methods=["GET"])
@require_roles("ADMIN")
def admin_get_user(user_id):
    """Retrieve a user profile without password hash (ADMIN only)."""
    try:
        user = OPS_REPO.get_user(user_id)
        return jsonify({"success": True, "user": user})
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404


@app.route("/api/admin/users/<user_id>/role", methods=["PATCH"])
@require_roles("ADMIN")
def admin_update_user_role(user_id):
    """Update user role/department (ADMIN only; blocks self-change and last-admin demotion)."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"success": False, "error": "JSON request body is required."}), 400

    try:
        updated = OPS_REPO.update_user_role(
            target_user_id=user_id,
            new_role=body.get("role"),
            acting_admin_id=g.current_user["user_id"],
            department=body.get("department"),
        )
        return jsonify({"success": True, "user": updated})
    except ForbiddenError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404
    except ConflictError as exc:
        return jsonify({"success": False, "error": str(exc)}), 409


@app.route("/api/admin/users/<user_id>/disable", methods=["POST"])
@require_roles("ADMIN")
def admin_disable_user(user_id):
    """Disable a user account and revoke active refresh tokens (ADMIN only)."""
    try:
        updated = OPS_REPO.set_user_status(
            target_user_id=user_id,
            new_status="DISABLED",
            acting_admin_id=g.current_user["user_id"],
        )
        return jsonify({"success": True, "user": updated})
    except ForbiddenError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404
    except ConflictError as exc:
        return jsonify({"success": False, "error": str(exc)}), 409


@app.route("/api/admin/users/<user_id>/enable", methods=["POST"])
@require_roles("ADMIN")
def admin_enable_user(user_id):
    """Re-enable a disabled user account (ADMIN only)."""
    try:
        updated = OPS_REPO.set_user_status(
            target_user_id=user_id,
            new_status="ACTIVE",
            acting_admin_id=g.current_user["user_id"],
        )
        return jsonify({"success": True, "user": updated})
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404


@app.route("/api/users/assignees", methods=["GET"])
@require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
def list_assignees():
    """Return active users available for incident assignment (ADMIN and DMO only)."""
    return jsonify({
        "success": True,
        "assignees": OPS_REPO.list_assignees(),
    })


# ==========================================
# PROTECTED ALERT & INCIDENT APIS
# ==========================================


@app.route("/api/alerts", methods=["GET"])
@require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
def list_alerts():
    """List multi-hazard alerts (ADMIN and DISASTER_MANAGEMENT_OFFICER only)."""
    try:
        all_matching_geo = OPS_REPO.list_alerts(
            hazard=request.args.get("hazard") or None,
            severity=request.args.get("severity") or None,
            status=request.args.get("status") or None,
            location=request.args.get("location") or None,
            query=request.args.get("q") or None,
            state=request.args.get("state") or None,
            district=request.args.get("district") or None,
        )
        cls_filter = request.args.get("classification") or None
        alerts = (
            OPS_REPO.list_alerts(
                hazard=request.args.get("hazard") or None,
                severity=request.args.get("severity") or None,
                status=request.args.get("status") or None,
                location=request.args.get("location") or None,
                query=request.args.get("q") or None,
                state=request.args.get("state") or None,
                district=request.args.get("district") or None,
                classification=cls_filter,
            )
            if cls_filter
            else all_matching_geo
        )
        class_counts = {
            "total": len(all_matching_geo),
            "live": sum(1 for a in all_matching_geo if a.get("record_classification") in ("LIVE", "UNVERIFIED")),
            "stale": sum(1 for a in all_matching_geo if a.get("record_classification") == "STALE"),
            "historical": sum(1 for a in all_matching_geo if a.get("record_classification") == "HISTORICAL"),
            "demo": sum(1 for a in all_matching_geo if a.get("record_classification") == "DEMO"),
        }
        return jsonify({
            "success": True,
            "count": len(alerts),
            "classification_counts": class_counts,
            "notice": WORKFLOW_DISCLAIMER,
            "metadata": {
                "hazards": list(HAZARD_CATEGORIES),
                "severities": list(SEVERITY_LEVELS),
                "alert_statuses": list(ALERT_STATUSES),
                "officer_review_statuses": list(OFFICER_REVIEW_STATUSES),
                "review_actions": list(REVIEW_ACTIONS),
            },
            "alerts": alerts,
        })
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@app.route("/api/alerts/<alert_id>", methods=["GET"])
@require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
def get_alert(alert_id):
    """Retrieve single alert details and append-only officer review history."""
    try:
        alert = OPS_REPO.get_alert(alert_id)
        return jsonify({
            "success": True,
            "notice": WORKFLOW_DISCLAIMER,
            "alert": alert,
        })
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404


@app.route("/api/alerts/<alert_id>/review", methods=["POST"])
@require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
def review_alert(alert_id):
    """Record an officer review decision using authenticated server-side user identity."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"success": False, "error": "JSON request body is required."}), 400

    try:
        updated = OPS_REPO.review_alert(
            alert_id=alert_id,
            action=body.get("action"),
            actor_user=g.current_user,
            reason=body.get("reason"),
        )
        return jsonify({
            "success": True,
            "notice": WORKFLOW_DISCLAIMER,
            "alert": updated,
        })
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404
    except ConflictError as exc:
        return jsonify({"success": False, "error": str(exc)}), 409


@app.route("/api/incidents", methods=["GET", "POST"])
@require_auth
def incidents_collection():
    """List role-scoped incidents or register a new incident as authenticated user."""
    if request.method == "GET":
        try:
            incidents = OPS_REPO.list_incidents_for_user(
                current_user=g.current_user,
                hazard=request.args.get("hazard") or None,
                severity=request.args.get("severity") or None,
                status=request.args.get("status") or None,
                location=request.args.get("location") or None,
                query=request.args.get("q") or None,
                state=request.args.get("state") or None,
                district=request.args.get("district") or None,
            )
            return jsonify({
                "success": True,
                "count": len(incidents),
                "metadata": {
                    "hazards": list(HAZARD_CATEGORIES),
                    "severities": list(SEVERITY_LEVELS),
                    "incident_statuses": list(INCIDENT_STATUSES),
                    "progress_update_types": list(PROGRESS_UPDATE_TYPES),
                    "allowed_transitions": {
                        k: list(v) for k, v in ALLOWED_INCIDENT_TRANSITIONS.items()
                    },
                },
                "incidents": incidents,
            })
        except ForbiddenError as exc:
            return jsonify({"success": False, "error": str(exc)}), 403
        except ValidationError as exc:
            return jsonify({"success": False, "error": str(exc)}), 400

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"success": False, "error": "JSON request body is required."}), 400

    try:
        created = OPS_REPO.create_incident(
            hazard_category=body.get("hazard_category"),
            title=body.get("title"),
            location=body.get("location"),
            description=body.get("description"),
            severity=body.get("severity"),
            actor_user=g.current_user,
            linked_alert_id=body.get("linked_alert_id"),
            assigned_department=body.get("assigned_department"),
            assigned_user_id=body.get("assigned_user_id"),
            state=body.get("state"),
            district=body.get("district"),
        )
        return jsonify({"success": True, "incident": created}), 201
    except ForbiddenError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404


@app.route("/api/incidents/<incident_id>", methods=["GET"])
@require_auth
def get_incident(incident_id):
    """Retrieve a single incident with role-based visibility checks."""
    try:
        incident = OPS_REPO.get_incident_for_user(incident_id, g.current_user)
        can_manage = g.current_user["role"] in ("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
        return jsonify({
            "success": True,
            "allowed_next_statuses": (
                list(ALLOWED_INCIDENT_TRANSITIONS.get(incident["status"], ()))
                if can_manage
                else []
            ),
            "incident": incident,
        })
    except ForbiddenError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404


@app.route("/api/incidents/<incident_id>/history", methods=["GET"])
@require_auth
def get_incident_history(incident_id):
    """Retrieve chronological incident history with role-based visibility checks."""
    try:
        history = OPS_REPO.get_incident_history_for_user(incident_id, g.current_user)
        return jsonify({
            "success": True,
            "incident_id": incident_id,
            "history": history,
        })
    except ForbiddenError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404


@app.route("/api/incidents/<incident_id>/status", methods=["PATCH"])
@require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
def update_incident_status(incident_id):
    """Update incident lifecycle status (ADMIN and DISASTER_MANAGEMENT_OFFICER only)."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"success": False, "error": "JSON request body is required."}), 400

    try:
        updated = OPS_REPO.update_incident_status(
            incident_id=incident_id,
            new_status=body.get("status"),
            actor_user=g.current_user,
            note=body.get("note"),
        )
        return jsonify({
            "success": True,
            "allowed_next_statuses": list(
                ALLOWED_INCIDENT_TRANSITIONS.get(updated["status"], ())
            ),
            "incident": updated,
        })
    except ForbiddenError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404
    except ConflictError as exc:
        return jsonify({"success": False, "error": str(exc)}), 409


@app.route("/api/incidents/<incident_id>/assign", methods=["PATCH"])
@require_roles("ADMIN", "DISASTER_MANAGEMENT_OFFICER")
def assign_incident(incident_id):
    """Assign an incident to a department and/or responder (ADMIN and DMO only)."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"success": False, "error": "JSON request body is required."}), 400

    try:
        updated = OPS_REPO.assign_incident(
            incident_id=incident_id,
            assigned_department=body.get("assigned_department"),
            assigned_user_id=body.get("assigned_user_id"),
            actor_user=g.current_user,
            note=body.get("note"),
        )
        return jsonify({"success": True, "incident": updated})
    except ForbiddenError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404


@app.route("/api/incidents/<incident_id>/updates", methods=["POST"])
@require_auth
def submit_incident_update(incident_id):
    """Submit a department progress update or field report/evidence on an assigned incident."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"success": False, "error": "JSON request body is required."}), 400

    try:
        updated = OPS_REPO.add_incident_progress_update(
            incident_id=incident_id,
            update_type=body.get("update_type"),
            note=body.get("note"),
            actor_user=g.current_user,
        )
        return jsonify({"success": True, "incident": updated}), 201
    except ForbiddenError as exc:
        return jsonify({"success": False, "error": str(exc)}), 403
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except NotFoundError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404
    except ConflictError as exc:
        return jsonify({"success": False, "error": str(exc)}), 409


@app.route("/api/health", methods=["GET"])
def health():

    return jsonify({
        "status": "UDSS backend running"
    })
@app.route("/api/temperature-history", methods=["GET"])
def temperature_history():
    try:
        loc = resolve_monitoring_location(request.args.get("location_id"))
    except ValidationError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400

    req_lat = latitude if loc["location_id"] == "yamnampet-tg" else loc["latitude"]
    req_lon = longitude if loc["location_id"] == "yamnampet-tg" else loc["longitude"]

    url = "https://api.open-meteo.com/v1/forecast"

    params = {
        "latitude": req_lat,
        "longitude": req_lon,
        "hourly": [
            "temperature_2m"
        ],
        "past_days": 6,
        "forecast_days": 1,
        "timezone": "Asia/Kolkata"
    }

    try:
        response = requests.get(url, params=params, timeout=15)
        response.raise_for_status()
    except requests.RequestException as exc:
        return jsonify({
            "success": False,
            "error": f"Failed to retrieve weather data from Open-Meteo: {exc}",
        }), 502

    data = response.json()

    hourly = pd.DataFrame(data["hourly"])
    hourly["time"] = pd.to_datetime(hourly["time"])
    hourly["date"] = hourly["time"].dt.date

    today = pd.Timestamp.now(
        tz="Asia/Kolkata"
    ).date()

    completed_days = hourly[
        hourly["date"] < today
    ]

    daily = (
        completed_days
        .groupby("date")
        .agg(
            max_temperature=("temperature_2m", "max")
        )
        .reset_index()
        .tail(5)
    )

    return jsonify({
        "success": True,
        "history": [
            {
                "date": str(row["date"]),
                "temperature": round(
                    float(row["max_temperature"]), 2
                )
            }
            for _, row in daily.iterrows()
        ]
    })


@app.after_request
def apply_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.errorhandler(404)
def handle_not_found(_err):
    return jsonify({"success": False, "error": "Resource not found."}), 404


@app.errorhandler(405)
def handle_method_not_allowed(_err):
    return jsonify({"success": False, "error": "Method not allowed."}), 405


@app.errorhandler(413)
def handle_payload_too_large(_err):
    return jsonify({"success": False, "error": "Uploaded payload exceeds 4 MB limit."}), 413


@app.errorhandler(500)
def handle_internal_error(_err):
    return jsonify({"success": False, "error": "Internal server error."}), 500


if __name__ == "__main__":
    debug_mode = os.getenv("AAROH_DEBUG", "false").strip().lower() == "true"
    port = int(os.getenv("AAROH_PORT", "5000"))
    app.run(
        host="0.0.0.0",
        port=port,
        debug=debug_mode
    )