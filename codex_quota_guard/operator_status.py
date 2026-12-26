"""Human-readable operator output without changing the JSON command interface."""

from datetime import datetime


_STATES = {
    "ready": "pronto", "warning": "avviso", "checkpoint": "checkpoint",
    "held": "in attesa di dati validi", "suspended": "sospensione per quota",
    "maintenance": "manutenzione",
}
_FRESHNESS = {"fresh": "aggiornato", "stale": "scaduto", "missing": "assente",
              "grace": "tolleranza temporanea (ultimo campione valido)"}


def _cause(value):
    if value == "model_incompatible":
        return "modello incompatibile o contatore condiviso non verificato (model_incompatible)"
    if value == "quota_exhausted":
        return "soglia di sospensione raggiunta o quota ordinaria esaurita"
    if value == "threshold":
        return "soglia di sospensione raggiunta"
    if value == "ordinary_usage":
        return "quota ordinaria esaurita o non disponibile"
    if value == "threshold_and_ordinary_usage":
        return "soglia di sospensione raggiunta e quota ordinaria non disponibile"
    if value == "store_busy":
        return "contesa tra processi (store_busy)"
    if value == "timeout":
        return "tempo di lettura esaurito (timeout)"
    if value == "timeout_with_quota_evidence":
        return "tempo esaurito durante la verifica di nuove quote (timeout_with_quota_evidence)"
    if value == "io_error":
        return "errore temporaneo di lettura (io_error)"
    if value == "binding_mismatch":
        return "identità account non corrispondente (binding_mismatch)"
    return f"errore di verifica ({value})"


def _when(value):
    if value is None:
        return "—"
    try:
        return datetime.fromtimestamp(value).astimezone().strftime("%d/%m/%Y %H:%M:%S %Z")
    except (OverflowError, OSError, ValueError):
        return "non disponibile"


def format_status(result):
    mode = "disattivato"
    if result.get("installed"):
        mode = "shadow (solo osservazione)" if result.get("shadow") else "enforcement"
    elif result.get("observer_ready"):
        mode = "osservazione da terminale"
    lines = [f"Modalità  {mode}"]
    if "service" in result:
        service = result["service"]
        startup = {True: "sì", False: "no"}.get(service.get("enabled"), "non verificato")
        lines.append(f"Servizio systemd  {service['state']} · avvio al login {startup}")
        lines.append("Notifiche  " + ("canale locale presente" if result.get("desktop_available") else "non disponibili"))
    if "events" in result:
        lines.append(f"Hook configurati  {len(result['events'])}")
        trust = result.get("native_trust")
        if trust == "recorded":
            lines.append("Fiducia hook  autorizzazioni locali corrispondenti · esecuzione nel client da verificare")
        elif trust in ("pending", "disabled"):
            lines.append("Protezione incompleta · verifica Hooks nelle impostazioni di Codex o /hooks")
            if pending := result.get("native_trust_pending"):
                lines.append("  Da approvare  " + ", ".join(pending))
            if disabled := result.get("native_trust_disabled"):
                lines.append("  Disabilitati  " + ", ".join(disabled))
        else:
            lines.append("Protezione hook  non verificabile · controlla /hooks")
        lines.append("Turni in corso  nessuna interruzione garantita · usa Stop in Codex")
    if result.get("configuration") not in (None, "matching"):
        lines.append("Configurazione  da verificare")
    quota = result.get("quota")
    if not quota:
        if result.get("quota_failure"):
            return "\n".join([*lines, f"Stato quota non disponibile · {_cause(result['quota_failure'])}"])
        return "\n".join([*lines, "Ultimo campione e override  non verificabili"])
    freshness = _FRESHNESS.get(quota.get("freshness"), "assente")
    lines.append(f"Ultimo campione  {_when(quota.get('sampled_at'))} ({freshness})")
    for key, label in (("five_hour", "5 ore"), ("weekly", "7 giorni")):
        reading = (quota.get("windows") or {}).get(key)
        if reading:
            lines.append(f"Quota {label}  {reading['used_percent']}% utilizzato · "
                         f"reset {_when(reading['resets_at'])} · {freshness}")
        else:
            lines.append(f"Quota {label}  non disponibile")
        if levels := quota.get("thresholds", {}).get(key):
            lines.append(f"  Avviso {levels['warning']}% · checkpoint {levels['checkpoint']}% · blocco {levels['suspension']}%")
    if quota.get("ordinary_usage_allowed") is False:
        lines.append("Quota ordinaria non disponibile")
    if quota.get("block_reason"):
        label = "Causa della sospensione" if quota.get("override_until") else "Causa del blocco"
        lines.append(f"{label}  {_cause(quota['block_reason'])}")
    if quota.get("failure"):
        label = "Errore temporaneo" if quota.get("freshness") == "grace" else "Errore di lettura"
        lines.append(f"{label}  {quota['failure']}")
    if "grace_seconds" in quota:
        lines.append(f"Tolleranza temporanea  {quota['grace_seconds']} s")
    if quota.get("confirmed_models"):
        lines.append("Modelli qualificati dall'utente  " + ", ".join(quota["confirmed_models"]))
    if quota.get("security_failure"):
        lines.append(f"Verifica di sicurezza richiesta  {quota['security_failure']}")
    if (checkpoint := quota.get("checkpoint")) and checkpoint["state"] == "suspended":
        lines.append(f"Ultima sospensione  {_when(checkpoint['at'])} · {checkpoint['reason']}")
        for window, percent, _ in checkpoint["windows"]:
            lines.append(f"  {'5 ore' if window == 300 else '7 giorni'}  {percent}% utilizzato al blocco")
    lines.append(f"Stato quota  {_STATES.get(quota.get('state'), 'non disponibile')}")
    if "events" in result:
        until = quota.get("override_until")
        lines.append("Override  " + (f"fino al {_when(until)} · possibili crediti extra" if until else "disattivato"))
        if not result["events"] or result.get("configuration") != "matching":
            lines.append("Protezioni non verificabili")
        elif quota.get("freshness") == "grace":
            lines.append("Operazioni ammesse temporaneamente · aggiornamento in corso")
        elif quota.get("freshness") != "fresh":
            lines.append("Dati da aggiornare · cqg refresh")
            if quota.get("state") in ("held", "suspended"):
                lines.append("Blocco registrato · in attesa di una lettura valida")
        elif quota.get("state") in ("suspended", "held", "maintenance") and not until:
            lines.append("Blocco richiesto")
        if quota.get("security_failure") or quota.get("refresh_in_progress") or quota.get("state") == "maintenance":
            lines.append("Se il blocco persiste, verifica la causa e usa cqg resume")
        lines.append("Ultime risposte locali degli hook in questo avvio (applicazione da parte di Codex non confermata)")
        responses = quota.get("responses") or {}
        for name in result["events"]:
            info = responses.get(name)
            action = {"deny": "blocco richiesto", "neutral": "nessun veto", "advisory": "avviso"}
            if info:
                cause = f" · {_cause(info['failure'])}" if info.get("failure") else ""
                lines.append(f"  {name}  {action[info['action']]} · {_when(info['at'])}{cause}")
        missing = [name for name in result["events"] if name not in responses]
        if missing:
            lines.append("  Non osservati  " + ", ".join(missing))
    if quota.get("refresh_in_progress"):
        lines.append("Aggiornamento in corso o da verificare")
    if result.get("shadow"):
        simulated = quota.get("simulated")
        decision = "non disponibile"
        if simulated:
            decision = _STATES[simulated["state"]]
            if simulated["failure"]:
                decision += f" ({simulated['failure']})"
            elif freshness != "aggiornato":
                decision += " (storica)"
        lines.append(f"Ultima decisione simulata  {decision}")
    return "\n".join(lines)
