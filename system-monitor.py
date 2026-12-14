
#!/usr/bin/env python3

import json
import socket
import subprocess
import threading
import time
import logging
from http.server import BaseHTTPRequestHandler, HTTPServer

import psutil

PORT = 8000

BOOT_TIME = psutil.boot_time()

metrics = {}

# ---------------------------
# Logging
# ---------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)

logger = logging.getLogger("sys-monitor-api")


# ---------------------------
# Helpers
# ---------------------------

def format_duration(total_seconds):
    total_seconds = max(0, int(total_seconds))

    days, remainder = divmod(total_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)

    parts = []

    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")

    if hours or parts:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")

    if minutes or parts:
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")

    parts.append(f"{seconds} second{'s' if seconds != 1 else ''}")

    return ", ".join(parts)


# ---------------------------
# OS Age
# ---------------------------

def get_root_filesystem_birth_time():
    try:
        result = subprocess.run(
            ["stat", "-c", "%W", "/"],
            capture_output=True,
            check=False,
            text=True,
        )

        birth_time = int(result.stdout.strip())

        return birth_time if birth_time > 0 else None

    except (OSError, ValueError):
        return None


ROOT_FILESYSTEM_BIRTH_TIME = get_root_filesystem_birth_time()


def get_os_age():
    if ROOT_FILESYSTEM_BIRTH_TIME is None:
        return None

    elapsed_seconds = max(
        0,
        int(time.time()) - ROOT_FILESYSTEM_BIRTH_TIME
    )

    return f"{elapsed_seconds // 86400} days"


# ---------------------------
# Network Interface Detection
# ---------------------------

def get_active_interface():
    try:
        result = subprocess.run(
            ["ip", "route", "get", "1.1.1.1"],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )

        parts = result.stdout.split()

        if "dev" not in parts:
            raise ValueError("No network interface found in route")

        interface = parts[parts.index("dev") + 1]

        logger.info(
            "Selected network interface: %s",
            interface,
        )

        return interface

    except (
        subprocess.SubprocessError,
        OSError,
        ValueError,
        IndexError,
    ) as error:

        logger.error(
            "Failed to detect active network interface: %s",
            error,
        )

        return None


INTERFACE = get_active_interface()


# ---------------------------
# Temperature
# ---------------------------

def get_temperature():
    try:
        temps = psutil.sensors_temperatures()

        if not temps:
            return None

        core_readings = []
        package_readings = []
        fallback_readings = []

        for name, entries in temps.items():
            for entry in entries:
                current = entry.current
                if current is None:
                    continue

                label = entry.label or ""
                sensor = f"{name} {label}".lower()
                reading = float(current)

                # Per-core readings give a useful overall CPU temperature when
                # averaged. Package/control readings are the fallback on CPUs
                # that do not expose individual core temperatures.
                if "core" in sensor:
                    core_readings.append(reading)
                elif any(token in sensor for token in (
                    "coretemp", "k10temp", "cpu", "package", "tctl", "tdie",
                )):
                    package_readings.append(reading)
                else:
                    fallback_readings.append(reading)

        if core_readings:
            return round(sum(core_readings) / len(core_readings), 1)

        if package_readings:
            return round(max(package_readings), 1)

        if fallback_readings:
            return round(fallback_readings[0], 1)

        return None

    except (OSError, AttributeError, TypeError, ValueError):
        return None


# ---------------------------
# Network Sampler
# ---------------------------

previous_net = psutil.net_io_counters(pernic=True)
previous_net_time = time.monotonic()


def sampler():
    global metrics
    global previous_net
    global previous_net_time
    global INTERFACE

    logger.info("System monitoring sampler started")

    while True:
        try:
            cpu = psutil.cpu_percent()

            mem = psutil.virtual_memory()

            disk = psutil.disk_usage("/")

            uptime = int(time.time() - BOOT_TIME)

            # ---- Network Speed ----

            now = time.monotonic()

            net = psutil.net_io_counters(pernic=True)

            elapsed = now - previous_net_time

            download = 0.0
            upload = 0.0

            # Re-detect if interface is unavailable
            if not INTERFACE or INTERFACE not in net:
                new_interface = get_active_interface()

                if new_interface != INTERFACE:
                    logger.info(
                        "Network interface changed: %s -> %s",
                        INTERFACE,
                        new_interface,
                    )

                INTERFACE = new_interface

            if (
                INTERFACE
                and INTERFACE in net
                and INTERFACE in previous_net
                and elapsed > 0
            ):

                rx_diff = (
                    net[INTERFACE].bytes_recv
                    - previous_net[INTERFACE].bytes_recv
                )

                tx_diff = (
                    net[INTERFACE].bytes_sent
                    - previous_net[INTERFACE].bytes_sent
                )

                # Prevent negative speeds after interface resets
                rx_diff = max(0, rx_diff)
                tx_diff = max(0, tx_diff)

                download = (
                    rx_diff * 8
                ) / (elapsed * 1024 * 1024)

                upload = (
                    tx_diff * 8
                ) / (elapsed * 1024 * 1024)

            previous_net = net
            previous_net_time = now

            # ---- Metrics ----

            metrics = {
                "hostname": socket.gethostname(),

                "cpu_percent": cpu,
                "cpu_cores": psutil.cpu_count(),

                "memory_percent": mem.percent,
                "memory_used_gb": round(mem.used / (1024 ** 3), 2),
                "memory_total_gb": round(mem.total / (1024 ** 3), 2),

                "disk_percent": disk.percent,
                "disk_used_gb": round(disk.used / (1024 ** 3), 2),
                "disk_total_gb": round(disk.total / (1024 ** 3), 2),

                "temperature_c": get_temperature(),

                "load_avg": round(psutil.getloadavg()[0], 2),

                "uptime_seconds": uptime,
                "uptime": format_duration(uptime),

                "os_age": get_os_age(),

                "network_interface": INTERFACE,
                "download_speed_mbps": round(download, 2),
                "upload_speed_mbps": round(upload, 2),

                "timestamp": int(time.time()),
            }

            time.sleep(1)

        except Exception:
            logger.exception("Error in monitoring sampler")
            time.sleep(1)


# ---------------------------
# HTTP Handler
# ---------------------------

class InfoHandler(BaseHTTPRequestHandler):

    def do_GET(self):

        if self.path == "/info":

            self.send_response(200)

            self.send_header(
                "Content-Type",
                "application/json"
            )

            self.send_header(
                "Access-Control-Allow-Origin",
                "*"
            )

            self.end_headers()

            self.wfile.write(
                json.dumps(metrics).encode()
            )

        else:

            self.send_response(404)

            self.end_headers()

    def log_message(self, format, *args):
        return


# ---------------------------
# Run Server
# ---------------------------

if __name__ == "__main__":

    logger.info("Starting System Monitor API")

    logger.info("Hostname: %s", socket.gethostname())

    logger.info("Monitoring interface: %s", INTERFACE)

    threading.Thread(
        target=sampler,
        daemon=True
    ).start()

    server = HTTPServer(
        ("0.0.0.0", PORT),
        InfoHandler
    )

    logger.info("API listening on port %s", PORT)

    try:
        server.serve_forever()

    except KeyboardInterrupt:
        logger.info("Shutting down System Monitor API")

    finally:
        server.server_close()
