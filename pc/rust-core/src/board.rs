use crate::{courses, sim::Simulator, term};
use anyhow::{Context, Result, bail, ensure};
use chrono::{NaiveDateTime, Timelike};
use serde::Serialize;
use serialport::{ClearBuffer, SerialPort, SerialPortType};
use std::collections::BTreeMap;
use std::io::{self, Read, Write};
use std::time::{Duration, Instant};

const HEADER: usize = 12;
const CHUNK: usize = 24;
pub const TERM_CHUNK: usize = 96;
const SECTOR: u32 = 4096;
pub const DAY_FRAME_BYTES: usize = 1024;
pub const DAY_CAPACITY: usize = 15;

#[derive(Clone, Copy)]
struct FlashLayout {
    start: u32,
    bank_bytes: u32,
    magic: &'static [u8; 4],
    capacity: usize,
}

const REMINDERS: FlashLayout = FlashLayout {
    start: 0x1fe000,
    bank_bytes: SECTOR,
    magic: b"CRS1",
    capacity: courses::CAPACITY,
};
const TODAY: FlashLayout = FlashLayout {
    start: 0x1f6000,
    bank_bytes: 4 * SECTOR,
    magic: b"DAY1",
    capacity: DAY_CAPACITY,
};
const SEMESTER: FlashLayout = FlashLayout {
    start: TODAY.start - 2 * term::SLOT_BYTES,
    bank_bytes: term::SLOT_BYTES,
    magic: term::RAW_MAGIC,
    capacity: courses::CAPACITY,
};
pub const SCHEDULE_STORAGE_START: u32 = SEMESTER.start;

#[derive(Serialize)]
pub struct Port {
    pub name: String,
    pub label: String,
    pub preferred: bool,
}

pub fn ports() -> Result<Vec<Port>> {
    let mut ports: Vec<_> = serialport::available_ports()?
        .into_iter()
        .map(|port| {
            let (product, preferred) = match port.port_type {
                SerialPortType::UsbPort(usb) => (
                    usb.product.unwrap_or_default(),
                    usb.vid == 0x1a86 && usb.pid == 0x7021,
                ),
                _ => (String::new(), false),
            };
            let label = if product.is_empty() {
                port.port_name.clone()
            } else {
                format!("{} · {product}", port.port_name)
            };
            Port {
                name: port.port_name,
                label,
                preferred,
            }
        })
        .collect();
    ports.sort_by(|first, second| {
        second
            .preferred
            .cmp(&first.preferred)
            .then(first.name.cmp(&second.name))
    });
    Ok(ports)
}

#[derive(Clone, Copy, Debug, Default, Serialize)]
pub struct Alarm {
    pub enabled: bool,
    pub hour: u8,
    pub minute: u8,
}

#[derive(Clone, Serialize)]
pub struct Snapshot {
    pub port: String,
    pub simulated: bool,
    pub info: BTreeMap<String, String>,
    pub date: String,
    pub time: String,
    pub temperature: Option<f32>,
    pub rtc_ok: bool,
    pub led: bool,
    pub led_output: bool,
    pub ring: u8,
    pub remaining: u8,
    pub ring_time: Option<(u8, u8)>,
    pub flash: u8,
    pub format: u8,
    pub storage: u8,
    pub alarms: [Alarm; 5],
    pub face: u8,
    pub auto_seconds: u8,
    pub manual: bool,
    pub selected: u8,
    pub forecast_day: u8,
    pub dial: u8,
    pub english: bool,
    pub font: u8,
    pub tone: u8,
    pub sound: u8,
    pub schedule_count: Option<usize>,
    pub term_loaded: bool,
    pub course_fingerprint: Option<u32>,
}

impl Snapshot {
    fn new(port: String, simulated: bool) -> Self {
        Self {
            port,
            simulated,
            info: BTreeMap::new(),
            date: String::new(),
            time: String::new(),
            temperature: None,
            rtc_ok: false,
            led: false,
            led_output: false,
            ring: 0,
            remaining: 0,
            ring_time: None,
            flash: 0,
            format: 24,
            storage: 0,
            alarms: [Alarm::default(); 5],
            face: 0,
            auto_seconds: 0,
            manual: false,
            selected: 0,
            forecast_day: 0,
            dial: 0,
            english: false,
            font: 0,
            tone: 0,
            sound: 0,
            schedule_count: None,
            term_loaded: false,
            course_fingerprint: None,
        }
    }

    pub fn supports(&self, capability: &str) -> bool {
        self.info.get(capability).is_some_and(|value| value == "1")
    }

    pub fn clock(&self) -> Result<NaiveDateTime> {
        NaiveDateTime::parse_from_str(&format!("{} {}", self.date, self.time), "%Y-%m-%d %H:%M:%S")
            .context("无法读取板卡时间。")
    }
}

struct Serial {
    port: Box<dyn SerialPort>,
    pending: Vec<u8>,
}

impl Serial {
    fn request(&mut self, command: &str, prefix: &str) -> Result<String> {
        self.request_with_timeout(command, prefix, Duration::from_millis(850))
    }

    fn request_with_timeout(&mut self, command: &str, prefix: &str, timeout: Duration) -> Result<String> {
        self.pending.clear();
        self.port.clear(ClearBuffer::Input)?;
        self.port.write_all(format!("{command}\n").as_bytes())?;
        let deadline = Instant::now() + timeout;
        let mut bytes = [0_u8; 256];
        while Instant::now() < deadline {
            match self.port.read(&mut bytes) {
                Ok(count) => self.pending.extend_from_slice(&bytes[..count]),
                Err(error)
                    if matches!(
                        error.kind(),
                        io::ErrorKind::TimedOut | io::ErrorKind::Interrupted
                    ) => {}
                Err(error) => return Err(error.into()),
            }
            while let Some(index) = self.pending.iter().position(|byte| *byte == b'\n') {
                let line: Vec<_> = self.pending.drain(..=index).collect();
                let line = String::from_utf8_lossy(&line);
                let line = line.trim();
                if line.starts_with(prefix) || line.starts_with("ERR,") {
                    return Ok(line.to_owned());
                }
            }
            if self.pending.len() > 1024 {
                self.pending.clear();
            }
        }
        bail!("板卡回执超时（{command}）。")
    }
}

enum Link {
    Serial(Serial),
    Sim(Box<Simulator>),
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct Slot {
    address: u32,
    count: usize,
    generation: u16,
    magic: [u8; 4],
}

pub struct Board {
    link: Link,
    pub snapshot: Snapshot,
    fingerprint_slot: Option<Slot>,
}

impl Board {
    pub(crate) fn firmware_request(&mut self, command: &str, prefix: &str, timeout: Duration) -> Result<String> {
        match &mut self.link {
            Link::Serial(serial) => serial.request_with_timeout(command, prefix, timeout),
            Link::Sim(_) => bail!("模拟板卡不支持固件升级。"),
        }
    }

    pub fn connect(port: &str, simulated: bool) -> Result<Self> {
        let link = if simulated {
            Link::Sim(Box::new(Simulator::new()))
        } else {
            let mut serial = serialport::new(port, 115_200)
                .timeout(Duration::from_millis(90))
                .open()
                .with_context(|| format!("无法打开 {port}，请检查板卡连接及串口占用。"))?;
            serial
                .write_data_terminal_ready(true)
                .context("无法启用板载 USB 串口。")?;
            Link::Serial(Serial {
                port: serial,
                pending: Vec::new(),
            })
        };
        let mut board = Self {
            link,
            snapshot: Snapshot::new(port.to_owned(), simulated),
            fingerprint_slot: None,
        };
        // Disable streaming first so old unsolicited DATA lines cannot be taken as GET replies.
        ensure!(
            board.request("PING", "OK,PONG,")? == "OK,PONG,ClockLink1",
            "该端口未识别为 ClockLink 板卡。"
        );
        board.request("STREAM 0", "OK,STREAM,0")?;
        board.snapshot.info = board
            .request("INFO", "INFO,")?
            .split(',')
            .skip(1)
            .filter_map(|field| field.split_once('='))
            .map(|(key, value)| (key.to_owned(), value.to_owned()))
            .collect();
        board.sample()?;
        board.settings()?;
        if board.snapshot.supports("SCHED") {
            board.refresh_schedule()?;
        }
        Ok(board)
    }

    pub fn request(&mut self, command: &str, prefix: &str) -> Result<String> {
        let max_len = if self.snapshot.supports("TERM") {
            13 + 2 * TERM_CHUNK
        } else {
            63
        };
        ensure!(
            !command.is_empty()
                && command.len() <= max_len
                && command.bytes().all(|byte| (32..=126).contains(&byte)),
            "串口命令必须为 1–{max_len} 个 ASCII 字符。"
        );
        let mut attempts = 0;
        loop {
            let result = match &mut self.link {
                Link::Serial(serial) => serial.request(command, prefix)?,
                Link::Sim(sim) => sim.request(command, prefix)?,
            };
            if result == "ERR,EXT_IO" && attempts < 2 {
                attempts += 1;
                std::thread::sleep(Duration::from_millis(35));
            } else {
                ensure!(
                    !result.starts_with("ERR,"),
                    "板卡返回 {result}（{command}）。"
                );
                return Ok(result);
            }
        }
    }

    pub fn sample(&mut self) -> Result<()> {
        let data = self.request("GET", "DATA,")?;
        let value: Vec<_> = data.split(',').collect();
        ensure!(value.len() == 7, "板卡时间回执不完整。");
        let clock = NaiveDateTime::parse_from_str(
            &format!("{} {}", value[1], value[2]),
            "%Y-%m-%d %H:%M:%S",
        );
        // An invalid RTC can report a zero date. Keep that state visible so the user can set time.
        ensure!(value[5] == "0" || clock.is_ok(), "板卡时间回执无效。");
        self.snapshot.date = value[1].to_owned();
        self.snapshot.time = value[2].to_owned();
        self.snapshot.temperature = if value[4] == "1" {
            Some(value[3].parse::<i16>()? as f32 / 10.0)
        } else {
            None
        };
        self.snapshot.rtc_ok = value[5] == "1";
        self.snapshot.led = value[6] == "1";
        if self.snapshot.supports("CTL") {
            let status = self.number_fields("STATUS", "STATUS,", 7)?;
            if status[0] == 3 && self.snapshot.ring != 3 {
                self.snapshot.ring_time = clock
                    .ok()
                    .map(|clock| (clock.hour() as u8, clock.minute() as u8));
            } else if status[0] != 3 {
                self.snapshot.ring_time = None;
            }
            self.snapshot.ring = status[0];
            self.snapshot.remaining = status[1];
            self.snapshot.flash = status[2];
            self.snapshot.format = status[3];
            self.snapshot.led_output = status[5] != 0;
            self.snapshot.storage = status[6];
        }
        Ok(())
    }

    fn number_fields(&mut self, command: &str, prefix: &str, count: usize) -> Result<Vec<u8>> {
        let response = self.request(command, prefix)?;
        let values = response
            .strip_prefix(prefix)
            .context("板卡回执前缀无效。")?
            .split(',')
            .map(str::parse)
            .collect::<std::result::Result<Vec<_>, _>>()?;
        ensure!(values.len() == count, "板卡回执字段不完整（{command}）。");
        Ok(values)
    }

    pub fn settings(&mut self) -> Result<()> {
        if self.snapshot.supports("CTL") {
            let alarms = self.number_fields("ALARM GET", "ALARM,5,", 15)?;
            for (setting, values) in self.snapshot.alarms.iter_mut().zip(alarms.chunks_exact(3)) {
                *setting = Alarm {
                    enabled: values[0] == 1,
                    hour: values[1],
                    minute: values[2],
                };
            }
        }
        if self.snapshot.supports("FACE") {
            let values = if self.snapshot.supports("BROWSE") {
                self.number_fields("FACE GET+", "OK,FACE_STATE,", 5)?
            } else {
                self.number_fields("FACE GET", "OK,FACE_STATE,", 3)?
            };
            self.snapshot.face = values[0];
            self.snapshot.auto_seconds = values[1];
            self.snapshot.manual = values[2] == 1;
            if values.len() == 5 {
                self.snapshot.selected = values[3];
                self.snapshot.forecast_day = values[4];
            }
        }
        if self.snapshot.info.contains_key("DIALS") {
            let values = self.number_fields("DIAL GET", "OK,DIAL,", 2)?;
            self.snapshot.dial = values[0];
            self.snapshot.english = values[1] == 1;
        }
        if self.snapshot.info.contains_key("FONTS") {
            self.snapshot.font = self.number_fields("FONT GET", "OK,FONT,", 1)?[0];
        }
        if self.snapshot.info.contains_key("TONES") {
            self.snapshot.tone = self.number_fields("TONE GET", "OK,TONE,", 1)?[0];
        }
        if self.snapshot.supports("AUDIO") {
            self.snapshot.sound = self.number_fields("SND GET", "OK,SND,", 1)?[0];
        }
        Ok(())
    }

    fn read_flash(&mut self, address: u32, len: usize) -> Result<Vec<u8>> {
        self.read_flash_region("SCH", address, len)
    }

    pub(crate) fn read_flash_region(&mut self, region: &str, address: u32, len: usize) -> Result<Vec<u8>> {
        // The CDC bridge can truncate long hexadecimal replies. Keep each
        // reply below its packet buffering limit, including during read-back.
        const READ_BYTES: usize = 48;
        let mut output = Vec::with_capacity(len);
        while output.len() < len {
            let offset = output.len();
            let count = (len - offset).min(READ_BYTES);
            output.extend(self.read_flash_chunk(region, address + offset as u32, count)?);
        }
        Ok(output)
    }

    fn read_flash_chunk(&mut self, region: &str, address: u32, len: usize) -> Result<Vec<u8>> {
        let prefix = "OK,EXT,R,";
        let command = format!("{region} R {address:06X} {len:02X}");
        let mut read = || -> Result<Vec<u8>> {
            let response = self.request(&command, prefix)?;
            let hex = response
                .strip_prefix(prefix)
                .context("外置 Flash 回读格式错误。")?;
            ensure!(
                hex.len() == len * 2 && hex.bytes().all(|byte| byte.is_ascii_hexdigit()),
                "外置 Flash 回读长度错误。"
            );
            (0..len)
                .map(|index| Ok(u8::from_str_radix(&hex[index * 2..index * 2 + 2], 16)?))
                .collect()
        };
        read().or_else(|_| read()).or_else(|_| read())
    }

    pub(crate) fn write_flash(&mut self, command: &str, address: u32, values: &[u8]) -> Result<()> {
        let hex: String = values.iter().map(|byte| format!("{byte:02X}")).collect();
        self.request(&format!("{command} W {address:06X} {hex}"), "OK,EXT,W")?;
        Ok(())
    }

    fn active(&mut self, layout: FlashLayout) -> Result<Option<Slot>> {
        let mut selected: Option<Slot> = None;
        for address in [layout.start, layout.start + layout.bank_bytes] {
            let data = self.read_flash(address, HEADER)?;
            let magic = data[..4].try_into()?;
            let known = if layout.start == SEMESTER.start {
                &magic == term::RAW_MAGIC
                    || (&magic == term::PACKED_MAGIC && self.snapshot.supports("TERMZ"))
            } else {
                &magic == layout.magic
            };
            let count = u16::from_le_bytes([data[4], data[5]]);
            let generation = u16::from_le_bytes([data[6], data[7]]);
            let inverse = u32::from_le_bytes(data[8..12].try_into()?);
            let expected = !((u32::from(generation) << 16) | u32::from(count));
            if known
                && usize::from(count) <= layout.capacity
                && inverse == expected
                && selected
                    .is_none_or(|old| matches!(generation.wrapping_sub(old.generation), 1..=0x7fff))
            {
                selected = Some(Slot {
                    address,
                    count: usize::from(count),
                    generation,
                    magic,
                });
            }
        }
        Ok(selected)
    }

    pub fn refresh_schedule(&mut self) -> Result<usize> {
        if self.snapshot.supports("TERM")
            && let Some(slot) = self.active(SEMESTER)?
        {
            self.snapshot.term_loaded = slot.count > 0;
            self.snapshot.schedule_count = Some(slot.count);
            if self.fingerprint_slot != Some(slot) {
                self.snapshot.course_fingerprint = None;
                if slot.count > 0 && self.snapshot.supports("NEXT") {
                    self.snapshot.course_fingerprint = self.read_course_fingerprint(slot)?;
                }
                self.fingerprint_slot = Some(slot);
            }
            return Ok(slot.count);
        }
        let count = self.active(REMINDERS)?.map_or(0, |slot| slot.count);
        self.snapshot.term_loaded = false;
        self.snapshot.schedule_count = Some(count);
        self.snapshot.course_fingerprint = None;
        self.fingerprint_slot = None;
        Ok(count)
    }

    fn read_course_fingerprint(&mut self, slot: Slot) -> Result<Option<u32>> {
        let meta = self.read_flash(slot.address + HEADER as u32, 12)?;
        let word = |position| u16::from_le_bytes(meta[position..position + 2].try_into().unwrap()) as u32;
        let graphics = 24 + 4 * slot.count as u32 + 2 * word(2);
        let frames = word(4);
        let archive = u32::from_le_bytes(meta[8..12].try_into()?);
        let size = SEMESTER.bank_bytes;
        if graphics > size || frames > 4096 {
            return Ok(None);
        }
        let end = if &slot.magic == term::PACKED_MAGIC {
            if graphics + 8 > size {
                return Ok(None);
            }
            let table = self.read_flash(slot.address + graphics, 8)?;
            let heads = u16::from_le_bytes(table[0..2].try_into()?) as u32;
            let bodies = u16::from_le_bytes(table[2..4].try_into()?) as u32;
            let payload = u32::from_le_bytes(table[4..8].try_into()?);
            if heads > frames || bodies > frames || payload > size {
                return Ok(None);
            }
            graphics + 8 + (if heads == 0 { 0 } else { 4 * frames }) + 4 * (heads + bodies + 1) + payload
        } else {
            graphics + DAY_FRAME_BYTES as u32 * frames
        };
        if end > size || archive > size - end || end + archive + 8 + 2 * frames > size {
            return Ok(None);
        }
        let tag = self.read_flash(slot.address + end + archive, 8)?;
        Ok((tag[..4] == *term::COURSE_META).then(|| u32::from_le_bytes(tag[4..8].try_into().unwrap())))
    }

    pub fn upload(
        &mut self,
        keys: &[u32],
        allow_replace: bool,
        progress: impl FnMut(usize, usize),
    ) -> Result<usize> {
        ensure!(self.snapshot.supports("SCHED"), "板卡未提供课表存储。");
        ensure!(
            !self.snapshot.supports("TERM") || self.active(SEMESTER)?.is_none(),
            "板卡已使用整学期离线课表，请在上位机下发整学期。"
        );
        ensure!(keys.len() <= courses::CAPACITY, "提醒数量超过板卡容量。");
        ensure!(
            keys.windows(2).all(|pair| pair[0] < pair[1]),
            "提醒时间必须唯一并按顺序排列。"
        );
        let active = self.active(REMINDERS)?;
        let previous = active.map_or(0, |slot| slot.count);
        ensure!(previous == 0 || allow_replace, "板卡已有课表，请确认更换。");
        if keys.is_empty() && previous == 0 {
            self.snapshot.schedule_count = Some(0);
            return Ok(0);
        }
        let mut payload = Vec::with_capacity(keys.len() * 4);
        for key in keys {
            payload.extend(key.to_le_bytes());
        }
        self.write_slot(REMINDERS, active, keys.len(), &payload, progress)?;
        self.snapshot.schedule_count = Some(keys.len());
        Ok(keys.len())
    }

    pub fn upload_day(
        &mut self,
        date: u32,
        frames: &[u8],
        progress: impl FnMut(usize, usize),
    ) -> Result<usize> {
        ensure!(
            self.snapshot.supports("DAY"),
            "当前固件不支持板载今日课表。"
        );
        ensure!(
            !self.snapshot.supports("TERM"),
            "此板卡可以一次下发整学期课表。"
        );
        let count = frames.len() / DAY_FRAME_BYTES;
        ensure!(
            frames.len() % DAY_FRAME_BYTES == 0 && (1..=DAY_CAPACITY).contains(&count),
            "今日课表像素数据超出板卡容量。"
        );
        let active = self.active(TODAY)?;
        let mut payload = Vec::with_capacity(4 + frames.len());
        payload.extend(date.to_le_bytes());
        payload.extend(frames);
        self.write_slot(TODAY, active, count, &payload, progress)?;
        Ok(count)
    }

    pub fn upload_term(
        &mut self,
        timetable: &term::Term,
        allow_replace: bool,
        progress: impl FnMut(usize, usize),
    ) -> Result<()> {
        ensure!(
            self.snapshot.supports("TERM"),
            "当前固件不支持整学期离线课表。"
        );
        ensure!(timetable.magic == term::RAW_MAGIC || self.snapshot.supports("TERMZ"),
                "当前固件不支持压缩课表，请重新编码后下发。");
        let active = self.active(SEMESTER)?;
        let previous = match active {
            Some(slot) => slot.count,
            None => self.active(REMINDERS)?.map_or(0, |slot| slot.count),
        };
        ensure!(previous == 0 || allow_replace, "板卡已有课表，请确认更换。");
        self.write_slot(FlashLayout { magic: timetable.magic, ..SEMESTER }, active, timetable.keys, &timetable.body, progress)?;
        self.snapshot.term_loaded = true;
        self.snapshot.schedule_count = Some(timetable.keys);
        self.fingerprint_slot = None;
        let _ = self.refresh_schedule();
        Ok(())
    }

    pub fn clear_schedule(&mut self, progress: impl FnMut(usize, usize)) -> Result<usize> {
        if !self.snapshot.supports("TERM") {
            return self.upload(&[], true, progress);
        }
        let active = self.active(SEMESTER)?;
        // A committed empty semester also masks the migrated legacy slots.
        self.write_slot(SEMESTER, active, 0, &[0; 12], progress)?;
        self.snapshot.term_loaded = false;
        self.snapshot.schedule_count = Some(0);
        self.snapshot.course_fingerprint = None;
        self.fingerprint_slot = None;
        Ok(0)
    }

    fn write_slot(
        &mut self,
        layout: FlashLayout,
        active: Option<Slot>,
        count: usize,
        payload: &[u8],
        mut progress: impl FnMut(usize, usize),
    ) -> Result<()> {
        let address = if active.is_some_and(|slot| slot.address == layout.start) {
            layout.start + layout.bank_bytes
        } else {
            layout.start
        };
        let generation = active.map_or(1, |slot| slot.generation.wrapping_add(1));
        let command = if layout.start == SEMESTER.start && self.snapshot.supports("TERMZ") {
            "TSC"
        } else {
            "SCH"
        };
        let inverse = !((u32::from(generation) << 16) | count as u32);
        let mut body = Vec::with_capacity(8 + payload.len());
        body.extend((count as u16).to_le_bytes());
        body.extend(generation.to_le_bytes());
        body.extend(inverse.to_le_bytes());
        body.extend(payload);
        let chunk_size = if self.snapshot.supports("TERM") {
            TERM_CHUNK
        } else {
            CHUNK
        };
        let chunks = body.len().div_ceil(chunk_size);
        let sectors = (body.len() as u32 + 4).div_ceil(SECTOR);
        ensure!(
            sectors * SECTOR <= layout.bank_bytes,
            "课表数据超出板卡容量。"
        );
        let total = chunks * 2 + sectors as usize + 1;
        progress(0, total);
        for sector in 0..sectors {
            let erase = address + sector * SECTOR;
            self.request(&format!("{command} E {erase:06X}"), "OK,EXT,E")?;
            progress(sector as usize + 1, total);
        }
        ensure!(
            self.read_flash(address, HEADER)? == [0xff; HEADER],
            "板卡课表区擦除回读失败。"
        );
        for (index, chunk) in body.chunks(chunk_size).enumerate() {
            if chunk.iter().any(|&byte| byte != 0xff) {
                self.write_flash(command, address + 4 + (index * chunk_size) as u32, chunk)?;
            }
            progress(sectors as usize + index + 1, total);
        }
        for (index, chunk) in body.chunks(chunk_size).enumerate() {
            ensure!(
                self.read_flash(address + 4 + (index * chunk_size) as u32, chunk.len())? == chunk,
                "板卡课表数据回读不一致。"
            );
            progress(sectors as usize + chunks + index + 1, total);
        }
        let expected = Slot {
            address,
            count,
            generation,
            magic: *layout.magic,
        };
        // The write may have succeeded even if its acknowledgement was lost.
        let commit = self.write_flash(command, address, layout.magic);
        let actual = self.active(layout)?;
        if actual != Some(expected) {
            commit?;
            bail!("板卡课表提交回读失败。");
        }
        progress(total, total);
        Ok(())
    }
}
