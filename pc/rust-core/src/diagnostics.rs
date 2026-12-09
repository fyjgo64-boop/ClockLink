use crate::{board::Board, courses, time_ref::Reference};
use anyhow::{Context, Result, ensure};
use chrono::{NaiveDate, TimeDelta, Utc};
use serde_json::{Value, json};
use std::fs::{File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

pub const DURATION: Duration = Duration::from_secs(24 * 60 * 60);

pub struct Recording {
    file: File,
    path: PathBuf,
    starts: Instant,
    end_label: String,
    next_read: Instant,
    finished: bool,
    cursor: u32,
    last_rtc: Option<(u32, u32)>,
    last_click: Option<u32>,
    face: Option<u8>,
    samples: u32,
    dropped: u32,
}

impl Recording {
    pub fn start(directory: &Path, board: &Board) -> Result<Self> {
        let directory = directory.join("diagnostics");
        std::fs::create_dir_all(&directory)?;
        let now = courses::now();
        let path = directory.join(format!("ClockLink-timing-{}.jsonl", now.format("%Y%m%d-%H%M%S%.3f")));
        let file = OpenOptions::new().write(true).create_new(true).open(&path)
            .context("无法创建采集文件。")?;
        let mut recording = Self {
            file,
            path,
            starts: Instant::now(),
            end_label: (now + TimeDelta::hours(24)).format("%Y-%m-%d %H:%M:%S").to_string(),
            next_read: Instant::now(),
            finished: false,
            cursor: u32::MAX,
            last_rtc: None,
            last_click: None,
            face: None,
            samples: 0,
            dropped: 0,
        };
        recording.write(json!({
            "kind": "start", "schema": 1, "at": Utc::now().to_rfc3339(),
            "target_beijing": recording.end_label, "port": board.snapshot.port,
            "firmware": board.snapshot.info.get("FW"), "sound_flags": board.snapshot.sound,
            "simulated": board.snapshot.simulated,
        }))?;
        Ok(recording)
    }

    pub fn active(&self) -> bool {
        !self.finished
    }

    pub fn remaining(&self) -> u64 {
        if self.finished { 0 } else { DURATION.saturating_sub(self.starts.elapsed()).as_secs() }
    }

    pub fn state(&self) -> Value {
        json!({ "active": self.active(), "seconds": self.remaining(), "file": self.path,
                "ends_beijing": self.end_label, "samples": self.samples, "dropped": self.dropped })
    }

    fn write(&mut self, value: Value) -> Result<()> {
        let mut line = serde_json::to_vec(&value)?;
        line.push(b'\n');
        self.file.write_all(&line).context("写入采集日志失败。")
    }

    pub fn mark(&mut self, kind: &str, value: Value) -> Result<()> {
        if self.active() {
            self.write(json!({ "kind": kind, "at": Utc::now().to_rfc3339(), "value": value }))?;
        }
        Ok(())
    }

    pub fn stop(&mut self, reason: &str) -> Result<()> {
        self.mark("finish", json!({ "reason": reason, "samples": self.samples, "dropped": self.dropped }))?;
        self.finished = true;
        self.file.flush()?;
        Ok(())
    }

    pub fn poll(&mut self, board: &mut Board, reference: Option<&Reference>) -> Result<()> {
        if !self.active() || Instant::now() < self.next_read || !board.snapshot.supports("TRACE") {
            return Ok(());
        }
        self.next_read = Instant::now() + Duration::from_secs(1);
        if self.face != Some(board.snapshot.face) {
            self.face = Some(board.snapshot.face);
            self.mark("face", json!(board.snapshot.face))?;
        }
        for _ in 0..6 {
            let sent = Instant::now();
            let line = board.request(&format!("TRACE {:08X}", self.cursor), "OK,TRACE,")?;
            let rtt_ms = sent.elapsed().as_millis() as i64;
            let reference_now = reference.map(|source| source.now() - TimeDelta::milliseconds(rtt_ms / 2));
            let tail = line.strip_prefix("OK,TRACE,").context("板卡时序回执格式错误。")?;
            let mut fields = tail.splitn(3, ',');
            let first = u32::from_str_radix(fields.next().context("缺少采样序号。")?, 16)?;
            let uptime = u32::from_str_radix(fields.next().context("缺少板端计时。")?, 16)?;
            let payload = fields.next().context("缺少采样数据。")?;
            ensure!(payload.is_ascii() && payload.len() <= 72 && payload.len() % 24 == 0,
                    "板卡时序回执长度错误。");
            if self.cursor != u32::MAX && first < self.cursor {
                self.last_rtc = None;
                self.last_click = None;
                self.mark("board_restart", json!({"next_sequence": first}))?;
            } else if self.cursor != u32::MAX && first > self.cursor {
                let lost = first - self.cursor;
                self.dropped += lost;
                self.last_rtc = None;
                self.last_click = None;
                self.mark("buffer_gap", json!({"lost": lost}))?;
            }
            self.cursor = first;
            for sample in payload.as_bytes().chunks_exact(24) {
                let mut bytes = [0; 12];
                for (position, pair) in sample.chunks_exact(2).enumerate() {
                    bytes[position] = u8::from_str_radix(std::str::from_utf8(pair)?, 16)?;
                }
                let second = u32::from_le_bytes(bytes[0..4].try_into()?);
                let tick = u32::from_le_bytes(bytes[4..8].try_into()?);
                let click = u16::from_le_bytes(bytes[8..10].try_into()?);
                let oled = u16::from_le_bytes(bytes[10..12].try_into()?);
                let rtc = NaiveDate::from_ymd_opt(2000, 1, 1).unwrap().and_hms_opt(0, 0, 0).unwrap()
                    + TimeDelta::seconds(i64::from(second));
                let age = uptime.wrapping_sub(tick);
                let expected = reference_now.filter(|_| age < 70_000)
                    .map(|now| now - TimeDelta::milliseconds(i64::from(age)));
                let rtc_interval = self.last_rtc.filter(|(last, _)| last.checked_add(1) == Some(second))
                    .map(|(_, last_tick)| tick.wrapping_sub(last_tick));
                self.last_rtc = Some((second, tick));
                let click_delay = (click != u16::MAX).then_some(click);
                let click_interval = click_delay.map(|delay| tick.wrapping_add(u32::from(delay)))
                    .and_then(|click_tick| self.last_click.replace(click_tick).map(|last| click_tick.wrapping_sub(last)));
                self.write(json!({
                    "kind": "second", "seq": self.cursor, "board_tick_ms": tick,
                    "rtc_beijing": rtc.format("%Y-%m-%dT%H:%M:%S").to_string(),
                    "reference_beijing": expected.map(|time| time.format("%Y-%m-%dT%H:%M:%S%.3f").to_string()),
                    "rtc_offset_ms": expected.map(|time| (rtc - time).num_milliseconds()),
                    "reference_source": reference.filter(|_| expected.is_some()).map(|source| source.source.name),
                    "reference_rtt_ms": reference.filter(|_| expected.is_some()).map(|source| source.rtt.as_millis()),
                    "serial_rtt_ms": rtt_ms, "rtc_interval_ms": rtc_interval,
                    "click_delay_ms": click_delay, "click_interval_ms": click_interval,
                    "oled_complete_ms": (oled != u16::MAX).then_some(oled),
                }))?;
                self.cursor += 1;
                self.samples += 1;
            }
            if payload.len() < 72 {
                break;
            }
        }
        Ok(())
    }
}
