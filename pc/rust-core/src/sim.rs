use crate::{
    board::{Alarm, SCHEDULE_STORAGE_START, TERM_CHUNK},
    courses, term,
};
use anyhow::{Result, bail, ensure};
use chrono::{Duration, NaiveDateTime, Timelike};
use std::time::Instant;

pub struct Simulator {
    reference: NaiveDateTime,
    started: Instant,
    ring_until: Option<(u8, Instant)>,
    last_key: u32,
    flash_memory: Vec<u8>,
    alarms: [Alarm; 5],
    face: u8,
    face_since: Instant,
    auto_seconds: u8,
    dial: u8,
    font: u8,
    tone: u8,
    sound: u8,
    format: u8,
    flash: u8,
    led: u8,
}

impl Simulator {
    pub fn new() -> Self {
        Self {
            reference: courses::now(),
            started: Instant::now(),
            ring_until: None,
            last_key: 0,
            flash_memory: vec![0xff; (0x200000 - SCHEDULE_STORAGE_START) as usize],
            alarms: [Alarm::default(); 5],
            face: 0,
            face_since: Instant::now(),
            auto_seconds: 0,
            dial: 0,
            font: 0,
            tone: 0,
            sound: 0,
            format: 24,
            flash: 2,
            led: 0,
        }
    }

    fn clock(&self) -> NaiveDateTime {
        self.reference + Duration::from_std(self.started.elapsed()).unwrap_or_default()
    }

    fn ring(&mut self, seconds: u64, mode: u8) {
        self.ring_until = Some((
            mode,
            Instant::now() + std::time::Duration::from_secs(seconds),
        ));
    }

    fn alarm_keys(&self, starts: [usize; 2], magic: &[u8; 4], header: usize) -> Option<&[u8]> {
        let mut best: Option<(u16, &[u8])> = None;
        for start in starts {
            let sector = &self.flash_memory[start..];
            let count = u16::from_le_bytes([sector[4], sector[5]]);
            let generation = u16::from_le_bytes([sector[6], sector[7]]);
            let packed = !((u32::from(generation) << 16) | u32::from(count));
            if &sector[..4] == magic
                && packed.to_le_bytes() == sector[8..12]
                && usize::from(count) <= courses::CAPACITY
                && best.is_none_or(|(old, _)| matches!(generation.wrapping_sub(old), 1..=0x7fff))
            {
                best = Some((generation, &sector[header..header + usize::from(count) * 4]));
            }
        }
        best.map(|(_, data)| data)
    }

    fn scheduled(&self, key: u32) -> bool {
        let end = self.flash_memory.len();
        let keys = self
            .alarm_keys([0, term::SLOT_BYTES as usize], b"TRM1", 24)
            .or_else(|| self.alarm_keys([end - 8192, end - 4096], b"CRS1", 12));
        keys.is_some_and(|data| data.chunks_exact(4).any(|entry| entry == key.to_le_bytes()))
    }

    pub fn request(&mut self, command: &str, prefix: &str) -> Result<String> {
        let clock = self.clock();
        let key = courses::minute_key(clock)?;
        if key != self.last_key {
            self.last_key = key;
            if self.scheduled(key) {
                self.ring(60, 3);
            } else if self.alarms.iter().any(|alarm| {
                alarm.enabled
                    && u32::from(alarm.hour) == clock.hour()
                    && u32::from(alarm.minute) == clock.minute()
            }) {
                self.ring(60, 1);
            }
        }
        let remaining = self
            .ring_until
            .and_then(|(kind, end)| {
                end.checked_duration_since(Instant::now())
                    .map(|time| (kind, time.as_secs() + 1))
            })
            .unwrap_or((0, 0));
        let parts: Vec<_> = command.split_ascii_whitespace().collect();
        let response = match parts.as_slice() {
            ["PING"] => "OK,PONG,ClockLink1".into(),
            ["INFO"] => "INFO,FW=1.6,MCU=SIM,CTL=1,FACE=1,WX=1,WXK=9,FONTS=10,TONES=3,BROWSE=1,SCROLL=3,DIALS=3,SCHED=1,AUDIO=1,DAY=1,TERM=1,TERMZ=1".into(),
            ["GET"] => format!("DATA,{},{},235,1,1,{}", clock.date(), clock.format("%H:%M:%S"), self.led),
            ["STATUS"] => format!("STATUS,{},{:02},{},{},{},{},1", remaining.0, remaining.1,
                self.flash, self.format, self.led, self.led),
            ["STREAM", value] => format!("OK,STREAM,{value}"),
            ["KEYS"] => "OK,KEYS,00".into(),
            ["SETTIME", date, time] => {
                self.reference = NaiveDateTime::parse_from_str(&format!("{date} {time}"), "%Y-%m-%d %H:%M:%S")?;
                self.started = Instant::now();
                "OK,TIME_QUEUED".into()
            }
            ["TIME", "LIVE"] => "OK,TIME_LIVE".into(),
            ["LED", value] => { self.led = value.parse()?; format!("OK,LED,{value}") }
            ["DISPLAY", value] => { self.format = value.parse()?; format!("OK,DISPLAY,{value}") }
            ["ALARM", "FLASH", value] => { self.flash = value.parse()?; format!("OK,FLASH,{value}") }
            ["ALARM", "GET"] => {
                let fields: String = self.alarms.iter().map(|alarm| {
                    format!(",{},{:02},{:02}", u8::from(alarm.enabled), alarm.hour, alarm.minute)
                }).collect();
                format!("ALARM,5{fields}")
            }
            ["ALARM", "SET", index, time] => {
                let alarm = self.alarm(index)?;
                let (hour, minute) = time.split_once(':').ok_or_else(|| anyhow::anyhow!("闹钟时间无效。"))?;
                alarm.hour = hour.parse()?;
                alarm.minute = minute.parse()?;
                format!("OK,ALARM,{index},{time}")
            }
            ["ALARM", action @ ("ON" | "OFF"), index] => {
                let enabled = *action == "ON";
                self.alarm(index)?.enabled = enabled;
                format!("OK,ALARM,{index},{}", u8::from(enabled))
            }
            ["ALARM", "TEST"] => {
                if remaining.0 == 0 {
                    self.ring(8, 2);
                    "OK,ALARM_TEST,8".into()
                } else { "ERR,BUSY".into() }
            }
            ["ALARM", "STOP"] => { self.ring_until = None; "OK,ALARM_STOP".into() }
            ["FACE", "GET" | "GET+"] => {
                let steps = if self.auto_seconds == 0 { 0 } else {
                    self.face_since.elapsed().as_secs() / u64::from(self.auto_seconds)
                };
                let start = if self.face == 3 { 2 } else { self.face.min(1) };
                let face = if steps == 0 { self.face } else { [0, 1, 3][((u64::from(start) + steps) % 3) as usize] };
                if parts[1] == "GET+" { format!("OK,FACE_STATE,{face},{},0,0,0", self.auto_seconds) }
                else { format!("OK,FACE_STATE,{face},{},0", self.auto_seconds) }
            }
            ["FACE", "SET", value] => {
                self.face = value.parse()?;
                self.face_since = Instant::now();
                format!("OK,FACE_SET,{value}")
            }
            ["FACE", "AUTO", value] => {
                self.auto_seconds = value.parse()?;
                self.face_since = Instant::now();
                format!("OK,FACE_AUTO,{value}")
            }
            ["DIAL", "GET"] => format!("OK,DIAL,{},0", self.dial),
            ["DIAL", "SET", value] => { self.dial = value.parse()?; format!("OK,DIAL,{value},0") }
            ["FONT", "GET"] => format!("OK,FONT,{}", self.font),
            ["FONT", "SET", value] => { self.font = value.parse()?; format!("OK,FONT,{value}") }
            ["TONE", "GET"] => format!("OK,TONE,{}", self.tone),
            ["TONE", "SET", value] => { self.tone = value.parse()?; format!("OK,TONE,{value}") }
            ["SND", "GET"] => format!("OK,SND,{}", self.sound),
            ["SND", "SET", value] => { self.sound = value.parse()?; format!("OK,SND,{value}") }
            ["WEATHER", temp, humidity, ..] => format!("OK,WEATHER,{temp},{humidity}"),
            ["WXD", day, ..] => format!("OK,WXD,{day}"),
            ["WXCOMMIT"] => "OK,WXCOMMIT".into(),
            ["SCH" | "TSC", "E", address] => {
                let offset = Self::offset(address)?;
                ensure!(offset % 4096 == 0, "模拟课表擦除地址无效。");
                self.flash_memory[offset..offset + 4096].fill(0xff);
                "OK,EXT,E".into()
            }
            ["SCH", "R", address, count] => {
                let offset = Self::offset(address)?;
                let count = usize::from_str_radix(count, 16)?;
                ensure!(count <= TERM_CHUNK && offset + count <= self.flash_memory.len(), "模拟课表读取超出范围。");
                let data: String = self.flash_memory[offset..offset + count].iter().map(|byte| format!("{byte:02X}")).collect();
                format!("OK,EXT,R,{data}")
            }
            ["SCH" | "TSC", "W", address, data] => {
                let offset = Self::offset(address)?;
                let count = data.len() / 2;
                ensure!(data.is_ascii() && data.len() % 2 == 0 && count <= TERM_CHUNK && offset + count <= self.flash_memory.len(),
                     "模拟课表写入超出范围。");
                for index in 0..count {
                    self.flash_memory[offset + index] &= u8::from_str_radix(&data[index * 2..index * 2 + 2], 16)?;
                }
                "OK,EXT,W".into()
            }
            _ => "ERR,UNKNOWN_COMMAND".into(),
        };
        if !response.starts_with(prefix) && !response.starts_with("ERR,") {
            bail!("模拟板卡返回异常回执。");
        }
        Ok(response)
    }

    fn alarm(&mut self, index: &str) -> Result<&mut Alarm> {
        let index: usize = index.parse()?;
        ensure!((1..=self.alarms.len()).contains(&index), "闹钟序号无效。");
        Ok(&mut self.alarms[index - 1])
    }

    fn offset(address: &str) -> Result<usize> {
        let value = u32::from_str_radix(address, 16)?;
        ensure!(
            (SCHEDULE_STORAGE_START..0x200000).contains(&value),
            "模拟课表地址无效。"
        );
        Ok((value - SCHEDULE_STORAGE_START) as usize)
    }
}
