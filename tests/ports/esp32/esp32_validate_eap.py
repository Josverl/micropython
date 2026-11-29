# Goal: verify that ESP32 WLAN.connect rejects invalid EAP arguments.
# This is an API-validation test, not a successful-authentication test: no AP,
# RADIUS server, real username/password, or certificates are needed. The dummy
# SSID must never be used for a successful connection.
#
# Run on one ESP32 board with tests/run-tests.py. Enterprise-disabled firmware
# skips the test. Each line in the .exp file represents one configuration that
# must raise the expected exception, rather than silently accepting bad input.
# Cases cover required arguments, invalid values/types, and TLS argument gating.
# Passing these checks does not prove that any EAP method works over Wi-Fi.

try:
    import network

    network.WLAN.EAP_PWD
except (ImportError, AttributeError):
    print("SKIP")
    raise SystemExit

wlan = network.WLAN(network.WLAN.IF_STA)
wlan.active(True)


def rejected(name, arguments, expected=ValueError, message=None):
    try:
        wlan.connect("MP-enterprise-argument-test", **arguments)
    except expected as error:
        if message is not None:
            assert message in str(error)
        print(name, "rejected")
    else:
        raise AssertionError(name)


try:
    enterprise = wlan.SEC_WPA2_ENT
    rejected("missing_min_sec", {"eap_method": wlan.EAP_PWD})
    rejected("missing_eap_method", {"min_sec": enterprise})
    rejected("invalid_min_sec", {"min_sec": -1})
    rejected("invalid_eap_method", {"min_sec": enterprise, "eap_method": -1})
    rejected("method_type", {"min_sec": enterprise, "eap_method": "peap"}, TypeError)
    rejected("missing_username", {"min_sec": enterprise, "eap_method": wlan.EAP_PWD, "password": "test"})
    rejected("missing_password", {"min_sec": enterprise, "eap_method": wlan.EAP_PWD, "username": "test"})
    peap = {"min_sec": enterprise, "eap_method": wlan.EAP_PEAP, "username": "test", "password": "test"}
    rejected("missing_identity", peap)
    rejected("missing_ca", dict(peap, identity="anonymous"))
    if hasattr(wlan, "EAP_TLS"):
        # Check the message too: a missing-certificate error must not conceal
        # failure to require the TLS outer identity.
        rejected("tls_identity", {"min_sec": enterprise, "eap_method": wlan.EAP_TLS}, message="identity")
        rejected("tls_certificate", {"min_sec": enterprise, "eap_method": wlan.EAP_TLS, "identity": "anonymous"})
        rejected(
            "tls_private_key",
            {"min_sec": enterprise, "eap_method": wlan.EAP_TLS, "identity": "anonymous", "client_cert": b"test"},
        )
    else:
        # 4 is the numeric EAP-TLS selector. With TLS compiled out, its
        # certificate/key keywords must be rejected by the argument parser.
        rejected("tls_identity", {"min_sec": enterprise, "eap_method": 4, "client_cert": b"test"}, TypeError)
        rejected("tls_certificate", {"min_sec": enterprise, "eap_method": 4, "client_cert": b"test"}, TypeError)
        rejected("tls_private_key", {"min_sec": enterprise, "eap_method": 4, "private_key": b"test"}, TypeError)
finally:
    wlan.active(False)
