import json
import errno
import wifi
import socketpool
import adafruit_logging as logging
from adafruit_servokit import ServoKit
from adafruit_httpserver.request import Request
from adafruit_httpserver.response import FileResponse, JSONResponse, Response
from adafruit_httpserver.server import Server

logger = logging.getLogger("ClawRobot")
logger.setLevel(logging.INFO)


class InvalidCommandError(Exception):
    pass


class InvalidAngleError(Exception):
    pass


kit = ServoKit(channels=8)

PORT = 8889
SDK_MODE_ENABLED = False
DEFAULT_RESPONSE = "OK"

COMPONENTS = {
    "base": kit.servo[0],
    "arm1": kit.servo[1],
    "arm2": kit.servo[2],
    "wrist": kit.servo[3],
    "claw": kit.servo[4],
}

current_angles = {
    "base": 90,
    "arm1": 90,
    "arm2": 90,
    "wrist": 90,
    "claw": 0,
}


mac = wifi.radio.mac_address
ap_ssid = "Claw-" + "".join(f"{b:02x}" for b in mac)
wifi.radio.start_ap(ssid=ap_ssid, password="", max_connections=1)
logger.info(f"Access Point started with SSID: {ap_ssid}")

ip_addr = str(wifi.radio.ipv4_address_ap)
pool = socketpool.SocketPool(wifi.radio)
server = Server(pool, "/www")
sock = pool.socket(pool.AF_INET, pool.SOCK_DGRAM)
sock.bind((ip_addr, PORT))
sock.settimeout(0.1)
logger.info(f"Listening on {ip_addr}:{PORT}")


def home():
    for name, servo in COMPONENTS.items():
        angle = 0 if name == "claw" else 90
        servo.angle = angle
        current_angles[name] = angle
    logger.info("All servos moved to home position.")


def get_state():
    return ";".join(f"{name}:{current_angles[name]}" for name in COMPONENTS)


def enable_sdk_mode():
    global SDK_MODE_ENABLED
    SDK_MODE_ENABLED = True
    logger.info("SDK Mode enabled.")


def _html_response(request: Request, body: str, status_code: int = 200):
    """Return an HTML fragment response."""
    status_text = "OK" if status_code == 200 else "Error"
    return Response(
        request,
        body=body,
        content_type="text/html",
        status=(status_code, status_text),
    )


def _render_slider_value(component: str, angle: int) -> str:
    """Render a single slider output element (for direct target swap)."""
    return f"{angle}"


def _render_slider_value_oob(component: str, angle: int) -> str:
    """Render a slider output element with OOB swap attribute."""
    return f'<output id="{component}-val" hx-swap-oob="innerHTML">{angle}</output>'


def _render_all_slider_values_oob() -> str:
    """Render all slider outputs as OOB swap HTML fragments."""
    parts = []
    for component in ["base", "arm1", "arm2", "wrist"]:
        parts.append(_render_slider_value_oob(component, current_angles[component]))
    return "".join(parts)


@server.route("/")
def serve_index(request: Request):
    return FileResponse(request, "index.html")


@server.route("/api/state")
def api_state(request: Request):
    """Return all slider output elements as OOB swap HTML fragments."""
    return _html_response(request, _render_all_slider_values_oob())


@server.route("/api/set")
def api_set_angle(request: Request):
    """Set servo angle and return the updated output element."""
    params = request.query_params
    raw_component = params.get("component")
    if not raw_component:
        return _html_response(
            request,
            '<div class="error">Missing component parameter</div>',
            status_code=400,
        )

    component = raw_component.lower()
    if component not in COMPONENTS:
        return _html_response(
            request,
            f'<div class="error">Unknown component: {component}</div>',
            status_code=400,
        )

    raw_angle = params.get("angle")
    if raw_angle is None:
        return _html_response(
            request,
            '<div class="error">Missing angle parameter</div>',
            status_code=400,
        )

    try:
        angle = int(raw_angle)
    except ValueError:
        return _html_response(
            request,
            '<div class="error">Angle must be an integer</div>',
            status_code=400,
        )

    clamped_angle = max(0, min(180, angle))
    servo = COMPONENTS[component]
    servo.angle = clamped_angle
    current_angles[component] = clamped_angle
    logger.info(f"API set {component} → {clamped_angle}")

    # For claw, return nothing visible (no slider)
    if component == "claw":
        return _html_response(request, "")

    # Return just the output element for this slider
    return _html_response(request, _render_slider_value(component, clamped_angle))


@server.route("/api/home")
def api_home(request: Request):
    """Home all servos and return updated slider outputs as OOB swap."""
    home()
    return _html_response(request, _render_all_slider_values_oob())


@server.route("/api/wakeup")
def api_wakeup(request: Request):
    """Enable SDK mode."""
    enable_sdk_mode()
    return _html_response(request, '<span class="status">SDK Mode enabled</span>')


def parse_command(request: str):
    parts = request.lower().strip().split()
    cmd = parts[0] if parts else ""

    if cmd in ("state", "wakeup", "home"):
        return (cmd,)

    if cmd not in COMPONENTS:
        raise InvalidCommandError(f"Unknown component: {cmd}")
    action = parts[1] if len(parts) > 1 else None

    if cmd == "claw" and action in ("open", "close"):
        angle = 180 if action == "open" else 0
        return ("set", cmd, angle)

    if action in ("set", "inc", "dec") and len(parts) == 3:
        try:
            val = int(parts[2])
        except ValueError:
            raise InvalidAngleError(f"Invalid angle value: {parts[2]}")
        if not (0 <= val <= 180):
            raise InvalidAngleError(f"Angle out of range: {val}")
        return (action, cmd, val)

    raise InvalidCommandError(
        "Syntax error: use '<component> set|inc|dec <0 - 180>' or 'claw open|close' or 'state'"
    )


def execute_command(cmd_tuple):
    typ = cmd_tuple[0]
    if typ == "state":
        return get_state()

    _, comp, val = cmd_tuple
    servo = COMPONENTS[comp]

    if typ == "set":
        new_angle = val
    else:
        delta = val if typ == "inc" else -val
        new_angle = max(0, min(180, current_angles[comp] + delta))

    servo.angle = new_angle
    current_angles[comp] = new_angle
    logger.info(f"{comp} {typ} → {new_angle}")


def encode_response(res):
    resp = bytearray()
    resp.extend(str(res))
    return resp


server.start(ip_addr, 80)
logger.info(f"HTTP server listening on http://{ip_addr}:80")


udp_buffer = bytearray(1024)
while True:
    try:
        server.poll()
    except OSError:
        pass

    try:
        n_bytes, addr = sock.recvfrom_into(udp_buffer)
    except OSError as exc:
        if getattr(exc, "errno", None) == errno.ETIMEDOUT or (
            exc.args and isinstance(exc.args[0], str) and "timed out" in exc.args[0].lower()
        ):
            continue
        logger.exception(exc)
        continue
    data = bytes(udp_buffer[:n_bytes]).decode().strip()
    logger.info(f"Received: {data} from {addr}")

    try:
        parsed = parse_command(data)

        if parsed[0] == "wakeup":
            enable_sdk_mode()
        elif not SDK_MODE_ENABLED:
            raise InvalidCommandError("SDK Mode is not enabled.")

        if parsed[0] == "home":
            home()
        else:
            result = execute_command(parsed)

        result = result if result is not None else DEFAULT_RESPONSE
        sock.sendto(encode_response(result), addr)

    except (InvalidCommandError, InvalidAngleError) as e:
        logger.error(e)
        sock.sendto(encode_response(f"Error: {e}"), addr)

    except Exception as e:
        logger.exception(e)
        sock.sendto(encode_response(f"Error: {e}"), addr)
