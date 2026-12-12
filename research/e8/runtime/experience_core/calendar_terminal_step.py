"""The narrow compatibility step for one calendar exporter."""


def exact_terminal_typo(raw):
    lines = raw.decode("utf-8-sig").splitlines()
    if (not lines or lines[0].upper() != "BEGIN:VCALENDAR" or lines[-1].upper() != "END:VCALENDARD"
            or any(line.upper() in ("END:VCALENDAR", "END:VCALENDARD") for line in lines[:-1])):
        return None
    return ("\r\n".join([*lines[:-1], "END:VCALENDAR"]) + "\r\n").encode("utf8")
