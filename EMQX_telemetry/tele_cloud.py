import json
import ssl
import time
import threading
import math
import logging

from datetime import datetime, timezone

import paho.mqtt.client as mqtt
from pymavlink import mavutil


# =====================================================
# 1. EMQX CLOUD CONFIGURATION
# =====================================================

DRONE_ID = "UAV-KCNC-01"

MQTT_BROKER = "fff1a88e.ala.us-east-1.emqxsl.com"
MQTT_PORT = 8883

MQTT_USERNAME = "drone10"
MQTT_PASSWORD = "drone1010"

MQTT_TOPIC = f"drone/{DRONE_ID}/telemetry"

# Client ID must be unique on EMQX
MQTT_CLIENT_ID = f"{DRONE_ID}_PYTHON_BRIDGE"

MQTT_KEEPALIVE = 60
SEND_INTERVAL = 0.5

mqtt_connected = threading.Event()
mqtt_client = None

# GPS base: FPTU HCMC
BASE_LATITUDE = 10.84142
BASE_LONGITUDE = 106.81004

FLIGHT_MODES = ["GUIDED", "LOITER", "AUTO", "RTL"]


# =====================================================
# MQTT CALLBACKS
# =====================================================
def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code == 0:
        connected_event.set()
        print("[+] Connected to EMQX Cloud", flush=True)
        print(f"[+] Topic: {MQTT_TOPIC}", flush=True)
    else:
        connected_event.clear()
        print(f"[X] Connection rejected: {reason_code}", flush=True)


def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
    connected_event.clear()
    print(f"[!] MQTT disconnected: {reason_code}", flush=True)


# =====================================================
# GENERATE SIMULATED TELEMETRY
# =====================================================
def generate_simulated_telemetry():
    elapsed = time.monotonic() - simulation_start

    # GPS: dao động nhẹ
    latitude = BASE_LATITUDE + 0.00003 * math.sin(elapsed / 5)
    longitude = BASE_LONGITUDE + 0.00003 * math.cos(elapsed / 5)

    # Altitude: dao động từ khoảng 13m đến 15m
    altitude = 14 + 1 * math.sin(elapsed / 4)

    # Speed: tăng và giảm nhẹ
    speed = 0.5 + 0.1 * math.sin(elapsed / 6)

    # Battery: giảm 1% sau mỗi 20 giây
    battery_remaining = max(
        0,
        90 - int(elapsed // 20)
    )

    # Voltage: bắt đầu 18V, giảm 0.1V sau mỗi 5 giây
    battery_voltage = max(
        0.0,
        18.0 - int(elapsed // 5) * 0.1
    )

    # Attitude
    roll = 15 * math.sin(elapsed / 3)
    pitch = 10 * math.cos(elapsed / 4)
    yaw = (elapsed * 8) % 360

    # GPS satellites
    satellites = max(
        8,
        min(12, 10 + int(2 * math.sin(elapsed / 6)))
    )

    # Flight mode
    flight_mode = FLIGHT_MODES[
        int(elapsed // 20) % len(FLIGHT_MODES)
    ]

    return {
        "drone_id": DRONE_ID,
        "latitude": round(latitude, 7),
        "longitude": round(longitude, 7),
        "altitude": round(altitude, 2),
        "speed": round(max(0, speed), 2),
        "battery_voltage": round(battery_voltage, 2),
        "battery_remaining": battery_remaining,
        "flight_mode": flight_mode,
        "roll": round(roll, 2),
        "pitch": round(pitch, 2),
        "yaw": round(yaw, 2),
        "gps_satellites": satellites,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


# =====================================================
# MAIN
# =====================================================
def main():
    global simulation_start

    if not MQTT_USERNAME or not MQTT_PASSWORD:
        print("[X] Please configure EMQX_USERNAME and EMQX_PASSWORD.", flush=True)
        return

    print("[*] Starting telemetry simulator...", flush=True)
    print("[*] Publish interval: 8 seconds", flush=True)
    print("[*] No Mission Planner connection required.", flush=True)

    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=MQTT_CLIENT_ID,
        protocol=mqtt.MQTTv311
    )

    client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)

    client.tls_set(
        cert_reqs=ssl.CERT_REQUIRED,
        tls_version=ssl.PROTOCOL_TLS_CLIENT
    )

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.reconnect_delay_set(min_delay=1, max_delay=30)

    try:
        print(f"[*] Connecting to {MQTT_BROKER}:{MQTT_PORT} ...", flush=True)

        client.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)
        client.loop_start()

        if not connected_event.wait(timeout=20):
            print("[X] MQTT connection timeout.", flush=True)
            return

        simulation_start = time.monotonic()

        print("[+] Publishing every 8 seconds. Press Ctrl+C to stop.", flush=True)

        while True:
            if not connected_event.is_set():
                print("[!] Waiting for MQTT reconnection...", flush=True)
                time.sleep(1)
                continue

            data = generate_simulated_telemetry()

            payload = json.dumps(data, ensure_ascii=False)

            result = client.publish(
                MQTT_TOPIC,
                payload,
                qos=0,
                retain=False
            )

            if result.rc == mqtt.MQTT_ERR_SUCCESS:
                print(
                    "[PUBLISHED] "
                    f"Lat={data['latitude']} "
                    f"Lon={data['longitude']} "
                    f"Alt={data['altitude']}m "
                    f"Speed={data['speed']}m/s "
                    f"Voltage={data['battery_voltage']}V "
                    f"Battery={data['battery_remaining']}% "
                    f"Mode={data['flight_mode']} "
                    f"Time={data['timestamp']}",
                    flush=True
                )
            else:
                print(f"[X] Publish failed: {result.rc}", flush=True)

            time.sleep(SEND_INTERVAL)

    except KeyboardInterrupt:
        print("\n[*] Stopping simulator...", flush=True)

    except Exception as exc:
        print(
            f"[X] Runtime error: {type(exc).__name__}: {exc}",
            flush=True
        )

    finally:
        try:
            client.disconnect()
            client.loop_stop()
        except Exception:
            pass

        print("[+] Simulator stopped.", flush=True)


if __name__ == "__main__":
    main()