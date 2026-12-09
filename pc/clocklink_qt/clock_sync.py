def sync_text(state):
    state = state or {}
    phase = state.get("phase", "off")
    source = state.get("source") or {}
    check = state.get("check") or {}
    server = source.get("server", "")
    source_text = f"{source['name']} · {server}" if server else ""
    if phase == "synced":
        title = "已自动校时" if check.get("adjusted") else "已自动核对"
        rtc = check.get("rtc", "")
        return f"{title} · {source['name']}", f"{source_text}\n最近 RTC 回读 {rtc}（北京时间）"
    if phase == "demo":
        return "模拟时钟", "当前连接模拟板卡。"
    if phase == "observing":
        return "时序采集中", "记录 RTC 独立走时，采集结束后恢复自动校时。"
    if phase == "retry":
        detail = state.get("error") or ""
        if check.get("rtc"):
            detail += f"\n最近成功回读 {check['rtc']}（北京时间）"
        return "官方时源暂不可用 · 自动重试", detail
    if phase == "rtc_retry":
        return "板卡校时待重试", f"{source_text}\n{state.get('error') or ''}"
    if phase == "ringing":
        return "响铃结束后自动校时", source_text
    if phase == "pending":
        return "正在校时并回读 RTC", source_text
    if phase == "querying":
        return "正在获取官方时间", "香港天文台为主时源，NIST 为备用时源。"
    return "连接板卡后自动校时", "从官方 NTP 时源获取北京时间，连接后自动核对 RTC。"
