# Goal: prove that one ESP32 board can authenticate using WPA2-Enterprise
# and then exchange checked TCP data in both directions over that connection.
# Reporting isconnected() alone is insufficient: the data exchange also checks
# that the authenticated station obtained usable network connectivity.
#
# The multi-test runner coordinates a CPython host (instance0) and ONE
# MicroPython board (instance1), not two boards. The host creates the TCP
# endpoint and publishes its address/port to the board. WPA2 itself does not
# require this arrangement; it is used here to coordinate the data-path check.
# The physical AP and RADIUS server are independently configured lab fixtures.
#
# Requires MICROPY_WPA_HOST on the host and private
# /wpa-enterprise-test/config.json on the board. That file selects PWD, PEAP,
# a TTLS phase-2 method, or TLS, plus credentials, PEM paths and a UTC clock.
# Matching MICROPY_WPA_CASE/config["case"] selects an optional negative or
# lifecycle case; both participants must agree on the expected exchanges.
# Negative cases first prove valid connectivity, then check failure after
# changing a password, CA, key password, or clock. Lifecycle cases check a
# second data exchange after reconnecting or restoring correct credentials.
# Missing features/fixtures skip. A pass covers only the configured case and
# trial, not every EAP method, repeated-run reliability, WPA3, or band selection.

import socket
import time


def progress(message):
    # Metrics do not affect .exp comparison; flushing keeps the runner's
    # inactivity watchdog alive during authentication waits.
    multitest.output_metric(message)
    multitest.flush()


def receive(socket, size):
    # TCP may split a message across reads; compare only after receiving it all.
    data = b""
    while len(data) < size:
        chunk = socket.recv(size - len(data))
        if not chunk:
            raise OSError("Connection closed before the complete response")
        data += chunk
    return data


def disconnect_and_settle(wlan):
    wlan.disconnect()
    start = time.ticks_ms()
    while wlan.isconnected():
        if time.ticks_diff(time.ticks_ms(), start) > 5000:
            raise RuntimeError("WLAN did not disconnect")
        time.sleep_ms(100)
    # esp_wifi_disconnect() completes asynchronously after isconnected() clears.
    time.sleep_ms(500)


def connect_valid(wlan, ssid, arguments, description):
    for attempt in range(2):
        wlan.connect(ssid, **arguments)
        start = time.ticks_ms()
        last_progress = start
        while not wlan.isconnected():
            now = time.ticks_ms()
            if time.ticks_diff(now, start) > 30000:
                break
            if time.ticks_diff(now, last_progress) > 5000:
                progress("waiting for " + description)
                last_progress = now
            time.sleep_ms(100)
        if wlan.isconnected():
            return
        status = wlan.status()
        if attempt == 1:
            raise RuntimeError(description + " timed out", status)
        progress("retrying " + description + " after status " + str(status))
        disconnect_and_settle(wlan)
        wlan.config(reconnects=3)


def instance0():
    import os

    host = os.getenv("MICROPY_WPA_HOST")
    if not host:
        multitest.skip()
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((host, 0))
    server.listen()
    server.settimeout(2)
    # Share the dynamically allocated endpoint instead of assuming a free port.
    multitest.globals(IP=host, PORT=server.getsockname()[1])
    case = os.getenv("MICROPY_WPA_CASE", "positive")
    connections = 1 if case == "positive" else 2
    print("server ready")
    # The station must not start before the host listener is ready.
    multitest.next()
    start = time.monotonic()
    try:
        for _ in range(connections):
            start = time.monotonic()
            while True:
                try:
                    client, _ = server.accept()
                    break
                except socket.timeout:
                    if time.monotonic() - start > 70:
                        raise RuntimeError("Station did not reach the TCP endpoint")
                    progress("waiting for station")
            try:
                client.settimeout(5)
                assert receive(client, len(b"enterprise-test")) == b"enterprise-test"
                client.sendall(b"server-verified")
            finally:
                client.close()
        print("data verified")
    finally:
        server.close()


def instance1():
    import json
    import machine
    import network
    import os

    if not hasattr(network.WLAN, "EAP_PWD"):
        multitest.skip()
    try:
        os.stat("/wpa-enterprise-test/config.json")
    except OSError as error:
        if error.args[0] != 2:
            raise
        multitest.skip()
    with open("/wpa-enterprise-test/config.json") as file:
        config = json.load(file)
    # Certificate validity must use the host's UTC time, not the board's boot clock.
    machine.RTC().datetime(tuple(config["rtc"]))
    wlan = network.WLAN(network.WLAN.IF_STA)
    wlan.active(False)
    wlan.active(True)
    # Allow bounded recovery from a transient AP scan miss during valid connections.
    wlan.config(reconnects=3)
    mode = config["mode"]
    arguments = {"min_sec": wlan.SEC_WPA2_ENT}
    if mode == "pwd":
        arguments["eap_method"] = wlan.EAP_PWD
    elif mode == "peap":
        arguments["eap_method"] = wlan.EAP_PEAP
    elif mode.startswith("ttls-"):
        arguments["eap_method"] = wlan.EAP_TTLS
        arguments["ttls_phase2_method"] = {
            "ttls-eap": wlan.EAP_TTLS_PHASE2_EAP,
            "ttls-mschapv2": wlan.EAP_TTLS_PHASE2_MSCHAPV2,
            "ttls-mschap": wlan.EAP_TTLS_PHASE2_MSCHAP,
            "ttls-pap": wlan.EAP_TTLS_PHASE2_PAP,
            "ttls-chap": wlan.EAP_TTLS_PHASE2_CHAP,
        }[mode]
    elif mode in ("tls", "tls-encrypted"):
        if not hasattr(wlan, "EAP_TLS"):
            multitest.skip()
        arguments["eap_method"] = wlan.EAP_TLS
        with open(config["client_cert"], "rb") as file:
            arguments["client_cert"] = file.read()
        with open(config["private_key"], "rb") as file:
            arguments["private_key"] = file.read()
        if mode == "tls-encrypted":
            arguments["private_key_password"] = config["key_password"]
    else:
        raise ValueError("Unknown EAP test mode")
    if not mode.startswith("tls"):
        arguments["username"] = config["username"]
        arguments["password"] = config["password"]
    if mode != "pwd":
        with open(config["ca_cert"], "rb") as file:
            arguments["ca_cert"] = file.read()
        arguments["identity"] = "anonymous"
    # Keep config/arguments alive: the SDK borrows their credential and PEM buffers.
    multitest.next()
    try:
        connect_valid(wlan, config["ssid"], arguments, "EAP connection")
        print("WLAN connected")
        client = socket.socket()
        try:
            client.settimeout(5)
            client.connect((IP, PORT))
            client.sendall(b"enterprise-test")
            assert receive(client, len(b"server-verified")) == b"server-verified"
            print("reply verified")
        finally:
            client.close()
        case = config.get("case", "positive")
        if case != "positive":
            disconnect_and_settle(wlan)
            if case != "reconnect":
                wlan.config(reconnects=0)
            if case in ("wrong-password", "credential-change"):
                arguments["password"] = config["password"] + "-invalid"
            elif case == "wrong-ca":
                with open(config["wrong_ca"], "rb") as file:
                    arguments["ca_cert"] = file.read()
            elif case == "wrong-key-password":
                arguments["private_key_password"] = config["key_password"] + "-invalid"
            elif case == "expired-time":
                machine.RTC().datetime((2030, 1, 1, 1, 0, 0, 0, 0))
            if case != "reconnect":
                wlan.connect(config["ssid"], **arguments)
                start = time.ticks_ms()
                while not wlan.isconnected() and time.ticks_diff(time.ticks_ms(), start) < 30000:
                    if wlan.status() in (23, 202, 204):
                        break
                    progress("waiting for expected authentication rejection")
                    time.sleep_ms(1000)
                assert not wlan.isconnected(), "Invalid authentication unexpectedly connected"
                progress("authentication rejection verified with status " + str(wlan.status()))
                disconnect_and_settle(wlan)
                if case in ("wrong-password", "credential-change"):
                    arguments["password"] = config["password"]
                elif case == "wrong-ca":
                    with open(config["ca_cert"], "rb") as file:
                        arguments["ca_cert"] = file.read()
                elif case == "wrong-key-password":
                    arguments["private_key_password"] = config["key_password"]
                elif case == "expired-time":
                    machine.RTC().datetime(tuple(config["rtc"]))
            wlan.config(reconnects=3)
            connect_valid(wlan, config["ssid"], arguments, "EAP reconnection")
            client = socket.socket()
            try:
                client.settimeout(5)
                client.connect((IP, PORT))
                client.sendall(b"enterprise-test")
                assert receive(client, len(b"server-verified")) == b"server-verified"
            finally:
                client.close()
            progress("reconnection data verified")
    finally:
        wlan.disconnect()
        wlan.active(False)
