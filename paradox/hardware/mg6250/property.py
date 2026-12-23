from paradox.event import EventLevel

from ..spectra_magellan.property import property_map as spectra_magellan_property_map


def _trouble(text, tags=()):
    return {
        "level": EventLevel.CRITICAL,
        "tags": ["trouble", *tags],
        "message": {"True": text, "False": f"{text} restored"},
    }


# The same property names as SP/MG, plus what only this panel publishes. The
# alarm properties stay at debug level: event 47 "Zone in alarm" from the log is
# the critical one, and both would notify for one alarm.
property_map = {
    **spectra_magellan_property_map,
    "ac": {"level": EventLevel.DEBUG, "message": "AC voltage is {value}V"},
    "arm_away": {
        "level": EventLevel.DEBUG,
        "message": {
            "True": "{Type} {label} full arm is active",
            "False": "{Type} {label} full arm is inactive",
        },
    },
    "generated_alarm": {
        "level": EventLevel.DEBUG,
        "message": {
            "True": "Zone {label} has an alarm in memory",
            "False": "Zone {label} alarm memory cleared",
        },
    },
    "presently_in_alarm": {
        "level": EventLevel.DEBUG,
        "message": {
            "True": "Zone {label} presently in alarm",
            "False": "Zone {label} no longer in alarm",
        },
    },
    "low_battery": {
        "level": EventLevel.CRITICAL,
        "tags": ["trouble", "battery"],
        "message": {
            "True": "{Type} {label} low battery",
            "False": "{Type} {label} battery OK",
        },
    },
    **{
        f"personal_channel_{n}_ftc_trouble": _trouble(
            f"Fail to communicate to personal channel {n}", ["communication"]
        )
        for n in range(1, 9)
    },
    **{
        f"central_path_{n}_ftc_trouble": _trouble(
            f"Fail to communicate to central station path {n}", ["communication"]
        )
        for n in range(1, 4)
    },
    **{
        f"central_{channel.lower()}_{n}_ftc_trouble": _trouble(
            f"Fail to communicate to central station channel {channel} {n}",
            ["communication"],
        )
        for channel in ("GPRS", "IP", "Land", "GSM")
        for n in (1, 2)
    },
    "battery_failure_trouble": _trouble("Console battery missing", ["battery"]),
    "panel_tamper_trouble": _trouble("Console tamper", ["tamper"]),
    "ac_overload_trouble": _trouble("Console AC overload", ["power"]),
    "rf_power_failure_trouble": _trouble("Wireless device power failure", ["power"]),
    "gsm_module_missing_trouble": _trouble("GSM module missing", ["gsm"]),
    "gsm_sim_1_missing_trouble": _trouble("SIM card 1 missing", ["gsm"]),
    "gsm_sim_2_missing_trouble": _trouble("SIM card 2 missing", ["gsm"]),
    "gprs_no_service_trouble": _trouble("GPRS no service", ["gsm"]),
    "ip_module_missing_trouble": _trouble("IP module missing", ["ip"]),
    "landline_no_service_trouble": _trouble(
        "Internal landline no service", ["telephone"]
    ),
    "gsm_no_service_trouble": _trouble("GSM no service", ["gsm"]),
    "internal_gprs_no_service_trouble": _trouble("Internal GPRS no service", ["gsm"]),
    "ip_no_service_trouble": _trouble("IP no service", ["ip"]),
    "target_state": {
        "level": EventLevel.DEBUG,
        "message": "{Type} {label} target state is {value}",
    },
}
