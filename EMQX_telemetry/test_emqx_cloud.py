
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

MQTT_BROKER = "fff1a88e.ala.us-east-1.emqxsl.com"
MQTT_PORT = 8883

MQTT_USERNAME = "drone10"
MQTT_PASSWORD = "drone1010"

MQTT_TOPIC = f"drone/{DRONE_ID}/telemetry"

# Client ID phải duy nhất trên EMQX
MQTT_CLIENT_ID = f"{DRONE_ID}_PYTHON_BRIDGE"
MQTT_KEEPALIVE = 60
SEND_INTERVAL = 0.5

mqtt_connected = threading.Event()
mqtt_client = None


# =====================================================
# 2. MAVLINK CONFIGURATION
# =====================================================

MAVLINK_CONNECTION = "udpin:127.0.0.1:14550"

mav = None
vehicle_system_id = None


# =====================================================
# 3. TELEMETRY DATA
# =====================================================

telemetry = {
    "drone_id": DRONE_ID,
    "latitude": None,
    "longitude": None,
    "altitude": None,
    "speed": None,
    "battery_voltage": None,
    "battery_remaining": None,
    "flight_mode": None,
    "roll": None,
    "pitch": None,
    "yaw": None,
    "gps_satellites": None,
    "timestamp": None
}


# =====================================================
# 4. MQTT CALLBACKS
# =====================================================

def on_connect(client, userdata, flags, reason_code, properties):

    print(f"[MQTT] CONNACK: {reason_code}")

    if reason_code == 0:

        mqtt_connected.set()
        print("[+] MQTT kết nối thành công!")

    else:

        mqtt_connected.clear()
        print(f"[X] MQTT bị từ chối: {reason_code}")


def on_disconnect(
    client,
    userdata,
    disconnect_flags,
    reason_code,
    properties
):

    mqtt_connected.clear()

    print("\n[!] MQTT disconnected!")
    print(f"[!] Reason code: {reason_code.value}")
    print(f"[!] Reason detail: {reason_code}")

    print("[*] Paho sẽ thử kết nối lại nếu kết nối bị gián đoạn.")


def on_connect_fail(client, userdata):

    print("[!] Không thể kết nối tới MQTT Broker.")
    mqtt_connected.clear()


def on_publish(client, userdata, mid, reason_code, properties):

    if reason_code == 0:
        print(f"[MQTT] PUBACK thành công | MID: {mid}")
    else:
        print(f"[MQTT] Publish bị từ chối: {reason_code}")


# =====================================================
# 5. CONNECT MQTT
# =====================================================

def start_mqtt_bridge():

    global mqtt_client

    print("[*] Đang kết nối tới EMQX Cloud Broker...")

    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=MQTT_CLIENT_ID,
        protocol=mqtt.MQTTv311
    )

    client.username_pw_set(
        MQTT_USERNAME,
        MQTT_PASSWORD
    )

    # TLS configuration
    client.tls_set(
        cert_reqs=ssl.CERT_REQUIRED,
        tls_version=ssl.PROTOCOL_TLS_CLIENT
    )

    # Automatic reconnect delay
    client.reconnect_delay_set(
        min_delay=1,
        max_delay=30
    )

    # Enable MQTT logs
    logging.basicConfig(level=logging.WARNING)
    client.enable_logger()

    # Register callbacks
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_connect_fail = on_connect_fail
    client.on_publish = on_publish

    try:

        client.connect(
            MQTT_BROKER,
            MQTT_PORT,
            keepalive=MQTT_KEEPALIVE
        )

        # Start network loop once
        client.loop_start()

        # Wait for CONNACK
        if not mqtt_connected.wait(timeout=20):

            print("[X] Không nhận được MQTT CONNACK.")

            client.loop_stop()
            client.disconnect()

            return None

        mqtt_client = client

        print(
            f"[+] EMQX Connected: "
            f"{MQTT_BROKER}:{MQTT_PORT}"
        )

        print(f"[+] Client ID: {MQTT_CLIENT_ID}")
        print(f"[+] Topic: {MQTT_TOPIC}")

        return client

    except Exception as e:

        print(f"[X] MQTT connection error: {e}")

        try:
            client.disconnect()
            client.loop_stop()
        except Exception:
            pass

        return None


# =====================================================
# 6. CONNECT MISSION PLANNER
# =====================================================

def connect_mavlink():

    global mav
    global vehicle_system_id

    print(
        f"[*] Đang lắng nghe Mission Planner tại "
        f"{MAVLINK_CONNECTION}..."
    )

    try:

        mav = mavutil.mavlink_connection(
            MAVLINK_CONNECTION
        )

        print("[*] Đang chờ Heartbeat...")

        heartbeat = mav.wait_heartbeat(timeout=60)

        if heartbeat is None:

            print("[X] Không nhận được Heartbeat.")
            return False

        vehicle_system_id = heartbeat.get_srcSystem()

        print(
            f"[+] Nhận Heartbeat "
            f"(System ID: {vehicle_system_id})"
        )

        if vehicle_system_id == 0:

            print(
                "[!] Cảnh báo: System ID = 0. "
                "Hãy kiểm tra nguồn Heartbeat trong Mission Planner."
            )

        return True

    except Exception as e:

        print(f"[X] MAVLink error: {e}")
        return False


# =====================================================
# 7. READ MAVLINK TELEMETRY
# =====================================================

def read_telemetry():

    msg = mav.recv_match(
        blocking=True,
        timeout=1
    )

    if msg is None:
        return

    # Ignore messages from other MAVLink systems
    if msg.get_srcSystem() != vehicle_system_id:
        return

    msg_type = msg.get_type()

    # GPS + ALTITUDE
    if msg_type == "GLOBAL_POSITION_INT":

        telemetry["latitude"] = msg.lat / 1e7
        telemetry["longitude"] = msg.lon / 1e7

        telemetry["altitude"] = (
            msg.relative_alt / 1000.0
        )

    # SPEED
    elif msg_type == "VFR_HUD":

        telemetry["speed"] = round(
            msg.groundspeed, 2
        )

    # BATTERY
    elif msg_type == "SYS_STATUS":

        if msg.voltage_battery != 65535:

            telemetry["battery_voltage"] = (
                msg.voltage_battery / 1000.0
            )

        if msg.battery_remaining >= 0:

            telemetry["battery_remaining"] = (
                msg.battery_remaining
            )

    # GPS SATELLITES
    elif msg_type == "GPS_RAW_INT":

        if msg.satellites_visible != 255:

            telemetry["gps_satellites"] = (
                msg.satellites_visible
            )

    # ATTITUDE
    elif msg_type == "ATTITUDE":

        telemetry["roll"] = round(
            math.degrees(msg.roll), 2
        )

        telemetry["pitch"] = round(
            math.degrees(msg.pitch), 2
        )

        telemetry["yaw"] = round(
            math.degrees(msg.yaw), 2
        )

    # FLIGHT MODE
    telemetry["flight_mode"] = mav.flightmode


# =====================================================
# 8. PUBLISH TELEMETRY
# =====================================================

def publish_telemetry(client):

    if not mqtt_connected.is_set():

        print("[!] MQTT chưa kết nối. Chờ reconnect...")
        return

    if not client.is_connected():

        print("[!] MQTT socket chưa sẵn sàng.")
        return

    telemetry["timestamp"] = (
        datetime.now(timezone.utc).isoformat()
    )

    payload = json.dumps(
        telemetry,
        ensure_ascii=False
    )

    try:

        info = client.publish(
            MQTT_TOPIC,
            payload,
            qos=1,
            retain=False
        )

        if info.rc != mqtt.MQTT_ERR_SUCCESS:

            print(
                f"[X] Publish error RC: {info.rc}"
            )

            return

        # Wait for PUBACK
        info.wait_for_publish(timeout=5)

        if info.is_published():

            print(
                f"[+] MQTT Published | "
                f"GPS: {telemetry['latitude']}, "
                f"{telemetry['longitude']} | "
                f"Altitude: {telemetry['altitude']} m | "
                f"Battery: {telemetry['battery_voltage']} V"
            )

        else:

            print("[!] Chưa nhận được PUBACK.")

    except Exception as e:

        print(f"[X] Publish exception: {e}")


# =====================================================
# 9. MAIN PROGRAM
# =====================================================

def main():

    client = start_mqtt_bridge()

    if client is None:
        return

    if not connect_mavlink():

        client.disconnect()
        client.loop_stop()

        return

    print("\n[*] Bắt đầu truyền telemetry...")
    print("[*] Nhấn Ctrl + C để dừng.\n")

    last_send = 0

    try:

        while True:

            # Read MAVLink
            read_telemetry()

            current_time = time.monotonic()

            # Publish every 0.5 seconds
            if current_time - last_send >= SEND_INTERVAL:

                if telemetry["latitude"] is not None:

                    publish_telemetry(client)

                else:

                    print(
                        "[*] Đang chờ dữ liệu GPS..."
                    )

                last_send = current_time

    except KeyboardInterrupt:

        print("\n[*] Đang dừng chương trình...")

    finally:

        mqtt_connected.clear()

        client.disconnect()
        client.loop_stop()

        print("[+] Đã đóng kết nối MQTT.")
        print("[+] Chương trình kết thúc.")


# =====================================================
# 10. RUN
# =====================================================

if __name__ == "__main__":

    main()
