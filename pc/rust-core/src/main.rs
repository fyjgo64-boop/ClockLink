mod board;
mod courses;
mod diagnostics;
mod firmware;
mod sim;
mod term;
mod time_ref;
mod weather;

use anyhow::{Context, Result, bail, ensure};
use board::Board;
use chrono::{Datelike, NaiveDateTime, NaiveTime};
use courses::Book;
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::{self, BufRead, Write};
use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, Sender};
use std::thread;
use std::time::{Duration, Instant};
use weather::{Location, Weather};

#[derive(Deserialize)]
struct Request {
    id: u64,
    action: String,
    #[serde(default)]
    args: Value,
}

impl Request {
    fn text(&self, name: &str) -> Result<&str> {
        self.args[name]
            .as_str()
            .with_context(|| format!("请求缺少有效的 {name}。"))
    }

    fn integer(&self, name: &str, min: u16, max: u16) -> Result<u16> {
        self.args[name]
            .as_u64()
            .and_then(|value| u16::try_from(value).ok())
            .filter(|value| (min..=max).contains(value))
            .with_context(|| format!("{name} 须在 {min}–{max} 范围内。"))
    }

    fn flag(&self, name: &str) -> bool {
        self.args[name].as_bool().unwrap_or(false)
    }
}

enum Message {
    Request(Request),
    Imported {
        id: u64,
        temporary: bool,
        result: Result<Book>,
    },
    Weather(Option<u64>, Result<Weather>),
    WeatherCities(u64, Result<Vec<Location>>),
    TimeReference(Result<time_ref::Reference>),
    InputError,
    End,
}

struct AutoClock {
    reference: Option<time_ref::Reference>,
    check: Option<time_ref::Check>,
    phase: &'static str,
    error: Option<String>,
    fetching: bool,
    pending: bool,
    next_fetch: Instant,
    next_check: Instant,
}

impl AutoClock {
    fn new() -> Self {
        Self {
            reference: None,
            check: None,
            phase: "off",
            error: None,
            fetching: false,
            pending: false,
            next_fetch: Instant::now(),
            next_check: Instant::now(),
        }
    }

    fn reference(&self) -> Option<&time_ref::Reference> {
        self.reference
            .as_ref()
            .filter(|reference| reference.fresh())
    }

    fn attach(&mut self, simulated: bool) {
        self.check = None;
        self.error = None;
        self.pending = !simulated && self.reference().is_some();
        self.phase = if simulated {
            "demo"
        } else if self.pending {
            "pending"
        } else {
            "querying"
        };
        self.next_check = Instant::now();
        if !self.pending {
            self.next_fetch = Instant::now();
        }
    }

    fn detach(&mut self) {
        self.phase = "off";
        self.check = None;
        self.pending = false;
        self.error = None;
    }

    fn poll(&mut self, board: &mut Board, sender: &Sender<Message>, measuring: bool) {
        if board.snapshot.simulated {
            return;
        }
        let now = Instant::now();
        if !self.fetching && now >= self.next_fetch {
            self.fetching = true;
            if self.reference().is_none() {
                self.phase = "querying";
            }
            let sender = sender.clone();
            thread::spawn(move || {
                let _ = sender.send(Message::TimeReference(time_ref::Reference::fetch()));
            });
        }
        if measuring {
            self.phase = "observing";
            return;
        }
        if self.phase == "synced"
            && (!board.snapshot.rtc_ok || board.snapshot.manual)
            && self.reference().is_some()
        {
            self.pending = true;
        }
        if !self.pending || now < self.next_check {
            return;
        }
        let Some(reference) = self.reference() else {
            self.pending = false;
            return;
        };
        if board.snapshot.ring != 0 {
            self.phase = "ringing";
            return;
        }
        let source = reference.source;
        match reference.check_board(board) {
            Ok(check) => {
                let result = if check.adjusted {
                    "自动校时成功"
                } else {
                    "自动比对通过"
                };
                event(
                    "log",
                    json!(format!(
                        "{result} · {} · RTC 回读 {}",
                        source.name, check.rtc
                    )),
                );
                self.check = Some(check);
                self.pending = false;
                self.error = None;
                self.phase = "synced";
            }
            Err(error) => {
                self.error = Some(format!("{error:#}"));
                self.phase = "rtc_retry";
                self.next_check = Instant::now() + time_ref::RETRY;
            }
        }
    }

    fn fetched(&mut self, result: Result<time_ref::Reference>, attached: bool) {
        self.fetching = false;
        match result {
            Ok(reference) => {
                self.reference = Some(reference);
                self.next_fetch = Instant::now() + time_ref::REFRESH;
                if attached {
                    self.next_check = Instant::now();
                    self.pending = true;
                    self.phase = "pending";
                    self.error = None;
                }
            }
            Err(error) => {
                self.next_fetch = Instant::now() + time_ref::RETRY;
                if attached {
                    self.phase = "retry";
                    self.error = Some(format!("{error:#}"));
                }
            }
        }
    }

    fn state(&self) -> Value {
        json!({
            "phase": self.phase,
            "source": self.reference.as_ref().map(|reference| reference.source),
            "check": self.check,
            "error": self.error,
        })
    }
}

struct Engine {
    board: Option<Board>,
    data: PathBuf,
    book: Book,
    sample_book: Option<Book>,
    weather: Option<Weather>,
    import_running: bool,
    weather_running: bool,
    weather_sent: Option<f64>,
    weather_retry: Instant,
    recording: Option<diagnostics::Recording>,
    failures: u8,
    last_settings: Instant,
    last_schedule: Instant,
    clock: AutoClock,
}

impl Engine {
    fn state(&self) {
        event(
            "state",
            json!({
                "board": self.board.as_ref().map(|board| &board.snapshot),
                "weather": self.weather,
                "weather_synced": self.weather_sent,
                "diagnostics": self.recording.as_ref().map(diagnostics::Recording::state),
                "clock_sync": self.clock.state(),
                "today": self.current_time().date().to_string(),
            }),
        );
    }

    fn book(&self) -> &Book {
        self.sample_book.as_ref().unwrap_or(&self.book)
    }

    fn preview(&self, lead: u16) -> Result<Value> {
        let book = self.book();
        let lessons = book.preview(lead, self.current_time())?;
        let reminders: std::collections::BTreeSet<_> = lessons
            .iter()
            .filter_map(|row| row.reminder.as_deref())
            .collect();
        let all_reminders: std::collections::BTreeSet<_> =
            lessons.iter().map(|row| row.start).collect();
        Ok(json!({
            "source": book.source, "lead": lead, "temporary": self.sample_book.is_some(),
            "fingerprint": if book.lessons.is_empty() { None } else { Some(term::fingerprint(book, lead)?) },
            "lessons": lessons, "reminders": reminders.len(), "capacity": courses::CAPACITY,
            "all_reminders": all_reminders.len(),
        }))
    }

    fn current_time(&self) -> NaiveDateTime {
        self.clock
            .reference()
            .map(time_ref::Reference::now)
            .or_else(|| {
                self.board
                    .as_ref()
                    .filter(|board| board.snapshot.rtc_ok && !board.snapshot.manual)
                    .and_then(|board| board.snapshot.clock().ok())
            })
            .unwrap_or_else(courses::now)
    }

    fn board(&mut self) -> Result<&mut Board> {
        self.board.as_mut().context("请先连接板卡。")
    }

    fn recording(&self) -> bool {
        self.recording.as_ref().is_some_and(diagnostics::Recording::active)
    }

    fn mark(&mut self, kind: &str, data: Value) {
        if let Some(recording) = self.recording.as_mut()
            && let Err(error) = recording.mark(kind, data)
        {
            event("log", json!(format!("采集日志 · {error:#}")));
        }
    }

    fn finish_recording(&mut self, reason: &str) -> Result<()> {
        if let Some(recording) = self.recording.as_mut().filter(|recording| recording.active()) {
            recording.stop(reason)?;
            self.clock.pending = true;
            self.clock.next_check = Instant::now();
            event("log", json!("时序采集已结束，可以导出日志。"));
        }
        Ok(())
    }

    fn fetch_weather(&mut self, sender: &Sender<Message>, id: Option<u64>, location: Location) {
        self.weather_running = true;
        let sender = sender.clone();
        thread::spawn(move || {
            let name = location.name.clone();
            let result = Weather::fetch(location).with_context(|| format!("更新{name}天气失败。"));
            let _ = sender.send(Message::Weather(id, result));
        });
    }

    fn automatic_weather(&mut self, sender: &Sender<Message>) {
        if self.weather_running || Instant::now() < self.weather_retry {
            return;
        }
        let today = self.clock.reference().map(time_ref::Reference::now).unwrap_or_else(courses::now).date().to_string();
        if !self.board.as_ref().is_some_and(|board| {
            !board.snapshot.simulated && board.snapshot.supports("WX") && board.snapshot.rtc_ok
                && !board.snapshot.manual && board.snapshot.date == today
        }) {
            return;
        }
        let now = chrono::Utc::now().timestamp() as f64;
        let fresh = self.weather.as_ref().filter(|weather| {
            now - weather.fetched_at < 3.0 * 3600.0 && weather.days.len() == 7 && weather.days[0].date == today
        });
        if let Some(weather) = fresh {
            if self.weather_sent != Some(weather.fetched_at) {
                let board = self.board.as_mut().unwrap();
                match weather.sync(board) {
                    Ok(()) => {
                        self.weather_sent = Some(weather.fetched_at);
                        event("log", json!(format!("天气已自动同步 · {}",weather.location.name)));
                    }
                    Err(error) => {
                        self.weather_retry = Instant::now() + Duration::from_secs(60);
                        event("log", json!(format!("自动同步天气稍后重试 · {error}")));
                    }
                }
            }
        } else {
            let location = self.weather.as_ref().map(|weather| weather.location.clone()).unwrap_or_default();
            self.fetch_weather(sender, None, location);
        }
    }

    fn poll(&mut self, sender: &Sender<Message>) {
        if self.recording.as_ref().is_some_and(|recording| recording.active() && recording.remaining() == 0) {
            let _ = self.finish_recording("24h");
            self.state();
        }
        if self.board.is_none() {
            return;
        }
        let sample = self.board.as_mut().unwrap().sample();
        match sample {
            Ok(()) => {
                self.failures = 0;
                let measuring = self.recording();
                let board = self.board.as_mut().unwrap();
                if self.last_settings.elapsed() >= Duration::from_millis(900) {
                    if let Err(error) = board.settings() {
                        event("log", json!(format!("读取板卡设置：{error}")));
                    }
                    self.last_settings = Instant::now();
                }
                if self.last_schedule.elapsed() >= Duration::from_secs(10)
                    && board.snapshot.supports("SCHED")
                {
                    if let Err(error) = board.refresh_schedule() {
                        board.snapshot.schedule_count = None;
                        event("log", json!(format!("读取板卡课表：{error}")));
                    }
                    self.last_schedule = Instant::now();
                }
                self.clock.poll(board, sender, measuring);
                if let Some(recording) = self.recording.as_mut()
                    && let Err(error) = recording.poll(board, self.clock.reference())
                {
                    event("log", json!(format!("暂未读到时序采样 · {error:#}")));
                }
                self.automatic_weather(sender);
                self.state();
            }
            Err(error) => {
                self.failures += 1;
                if self.failures >= 3 {
                    self.mark("disconnected", json!("serial"));
                    self.board = None;
                    self.clock.detach();
                    event("log", json!(format!("板卡连接中断：{error}")));
                    self.state();
                }
            }
        }
    }

    fn handle(&mut self, req: Request, sender: &Sender<Message>) -> Result<Option<Value>> {
        let action = req.action.as_str();
        let result = match action {
            "ports" => json!(board::ports()?),
            "connect" => {
                let simulated = req.flag("demo");
                let port = if simulated { "DEMO" } else { req.text("port")? };
                if !self.board.as_ref().is_some_and(|board| {
                    board.snapshot.port == port && board.snapshot.simulated == simulated
                }) {
                    self.board = None;
                    self.clock.detach();
                    self.state();
                    self.board = Some(Board::connect(port, simulated)?);
                    self.clock.attach(simulated);
                    self.weather_sent = None;
                    self.weather_retry = Instant::now();
                    self.mark("connected", json!(port));
                }
                self.failures = 0;
                self.last_settings = Instant::now();
                self.last_schedule = Instant::now();
                self.state();
                json!({ "port": port })
            }
            "disconnect" => {
                self.mark("disconnected", json!("manual"));
                self.board = None;
                self.clock.detach();
                self.state();
                Value::Null
            }
            "firmware_update" => {
                self.mark("firmware_update", json!("start"));
                let image = firmware::Image::load(Path::new(req.text("path")?))?;
                let board = self.board()?;
                let device = firmware::Device::current(&board.snapshot.port);
                firmware::transfer(board, &image, |done, total| {
                    event(
                        "firmware",
                        json!({ "phase": "write", "done": done, "total": total }),
                    );
                })?;
                self.board = None;
                self.clock.detach();
                self.state();
                event("firmware", json!({ "phase": "restart" }));
                let board =
                    device.wait(image.crc, || event("firmware", json!({ "phase": "usb" })))?;
                let version = board.snapshot.info.get("FW").cloned().unwrap_or_default();
                self.board = Some(board);
                self.clock.attach(false);
                self.weather_sent = None;
                self.weather_retry = Instant::now();
                self.mark("firmware_update", json!(version));
                self.failures = 0;
                self.last_settings = Instant::now();
                self.last_schedule = Instant::now();
                self.state();
                json!({ "version": version })
            }
            "get_book" => self.preview(self.book().lead)?,
            "restore_book" => {
                ensure!(!self.import_running, "请等待导入完成。");
                self.sample_book = None;
                self.preview(self.book.lead)?
            }
            "preview" => self.preview(req.integer("lead", 0, 120)?)?,
            "import" => {
                ensure!(!self.import_running, "课表正在导入。");
                let kind = req.text("kind")?.to_owned();
                let input = req.args["input"].as_str().unwrap_or("").to_owned();
                let lead = req.integer("lead", 0, 120)?;
                let current = self.current_time();
                let id = req.id;
                self.import_running = true;
                let sender = sender.clone();
                thread::spawn(move || {
                    let result = courses::import(&kind, &input, lead, current);
                    let _ = sender.send(Message::Imported {
                        id,
                        temporary: kind == "sample",
                        result,
                    });
                });
                return Ok(None);
            }
            "upload" => {
                ensure!(!self.import_running, "请等待课表导入完成。");
                let lead = req.integer("lead", 0, 120)?;
                let book = self.book().clone();
                let official = self.clock.reference().map(time_ref::Reference::now);
                let board = self.board()?;
                board.sample()?;
                ensure!(
                    board.snapshot.rtc_ok && !board.snapshot.manual,
                    "等待自动校时完成并确认板卡 RTC 正常后，再下发课表。"
                );
                let board_time = board.snapshot.clock()?;
                let current = official.unwrap_or(board_time);
                ensure!(
                    (board_time - current).num_seconds().abs() < 5,
                    "板卡正在等待自动校时，请在回读成功后再下发。"
                );
                let keys = book.keys(lead, current.max(board_time))?;
                let count = board.upload(&keys, req.flag("replace"), |done, total| {
                    event("upload", json!({ "done": done, "total": total }));
                })?;
                self.remember_lead(Book { lead, ..book });
                self.state();
                json!({ "count": count })
            }
            "upload_term" => {
                ensure!(!self.import_running, "请等待课表导入完成。");
                let lead = req.integer("lead", 0, 120)?;
                let book = Book {
                    lead,
                    ..self.book().clone()
                };
                let board = self.board()?;
                ensure!(
                    board.snapshot.supports("TERM"),
                    "当前固件不支持整学期离线课表。"
                );
                let days = serde_json::from_value(req.args["days"].clone())
                    .context("整学期课表画面无效。")?;
                let per_page = if req.args.get("lessons_per_page").is_some() {
                    usize::from(req.integer("lessons_per_page", 1, 2)?)
                } else {
                    2 // Keep uploads from the earlier desktop client readable.
                };
                let timetable = term::encode(&book, req.text("empty")?, days, per_page,
                    board.snapshot.supports("TERMZ"), board.snapshot.supports("NEXT"))?;
                board.upload_term(&timetable, req.flag("replace"), |done, total| {
                    event("upload", json!({ "done": done, "total": total }));
                })?;
                self.remember_lead(book);
                self.state();
                json!({
                    "count": timetable.keys, "days": timetable.days, "pages": timetable.frames,
                    "bytes": timetable.body.len() + 12, "term": true,
                    "compressed": timetable.magic == term::PACKED_MAGIC,
                })
            }
            "upload_day" => {
                ensure!(!self.import_running, "请等待课表导入完成。");
                let date = chrono::NaiveDate::parse_from_str(req.text("date")?, "%Y-%m-%d")
                    .context("今日课表日期无效。")?;
                let hex = req.text("frames")?;
                ensure!(
                    hex.len() <= 2 * board::DAY_FRAME_BYTES * board::DAY_CAPACITY
                        && hex.len() % (2 * board::DAY_FRAME_BYTES) == 0
                        && hex.bytes().all(|byte| byte.is_ascii_hexdigit()),
                    "今日课表像素数据无效。"
                );
                let frames: Vec<u8> = (0..hex.len())
                    .step_by(2)
                    .map(|offset| u8::from_str_radix(&hex[offset..offset + 2], 16))
                    .collect::<std::result::Result<_, _>>()?;
                let current = self.current_time().date();
                let board = self.board()?;
                board.sample()?;
                ensure!(
                    board.snapshot.rtc_ok
                        && !board.snapshot.manual
                        && date == current
                        && date == board.snapshot.clock()?.date(),
                    "请等自动校时完成、板卡日期与今日课表一致后再写入。"
                );
                let date_key = date.year() as u32 * 10000 + date.month() * 100 + date.day();
                let pages = board.upload_day(date_key, &frames, |done, total| {
                    event("day_upload", json!({ "done": done, "total": total }));
                })?;
                self.state();
                json!({ "pages": pages })
            }
            "clear" => {
                ensure!(req.flag("confirmed"), "请确认清除板卡课表。");
                let board = self.board()?;
                let term = board.snapshot.supports("TERM");
                let count = board.clear_schedule(|done, total| {
                    event("upload", json!({ "done": done, "total": total }));
                })?;
                self.state();
                json!({ "count": count, "term": term })
            }
            "refresh_schedule" => {
                let board = self.board()?;
                ensure!(board.snapshot.supports("SCHED"), "板卡未提供课表存储。");
                let count = board.refresh_schedule()?;
                self.state();
                json!({ "count": count })
            }
            "weather_cities" => {
                let country = req.text("country_code")?.to_owned();
                let query = req.text("query")?.to_owned();
                let sender = sender.clone();
                thread::spawn(move || {
                    let result = Location::search(&country, &query).context("搜索天气地点失败。");
                    let _ = sender.send(Message::WeatherCities(req.id, result));
                });
                return Ok(None);
            }
            "weather" => {
                ensure!(!self.weather_running, "天气正在更新。");
                let location = match req.args.get("location") {
                    Some(value) => {
                        serde_json::from_value(value.clone()).context("天气地点格式无效。")?
                    }
                    None => self
                        .weather
                        .as_ref()
                        .map(|weather| weather.location.clone())
                        .unwrap_or_default(),
                };
                self.fetch_weather(sender, Some(req.id), location);
                return Ok(None);
            }
            "sync_weather" => {
                let weather = self.weather.clone().context("请先获取所选地点的天气。")?;
                weather.sync(self.board()?)?;
                self.weather_sent = Some(weather.fetched_at);
                self.board()?.settings()?;
                self.state();
                Value::Null
            }
            "diagnostics_start" => {
                ensure!(!self.recording(), "时序采集已经开始。");
                let board = self.board.as_ref().context("请先连接板卡。")?;
                ensure!(board.snapshot.supports("TRACE"), "请升级到支持时序采集的固件。");
                let recording = diagnostics::Recording::start(&self.data, board)?;
                let result = recording.state();
                self.recording = Some(recording);
                self.state();
                result
            }
            "diagnostics_stop" => {
                self.finish_recording("manual")?;
                self.state();
                self.recording.as_ref().map(diagnostics::Recording::state).unwrap_or(Value::Null)
            }
            "diagnostics_mark" => {
                ensure!(self.recording(), "请先开始采集。");
                self.mark("operator", json!(req.text("label")?));
                Value::Null
            }
            "control" => {
                let result = self.control(&req)?;
                self.state();
                json!(result)
            }
            _ => bail!("未知的上位机操作。"),
        };
        Ok(Some(result))
    }

    fn control(&mut self, req: &Request) -> Result<String> {
        let board = self.board()?;
        let control = req.text("setting")?;
        if control == "alarm" || control == "alarm_enabled" {
            let index = req.integer("index", 1, 5)?;
            ensure!(
                board.snapshot.supports("CTL"),
                "当前固件不支持远程设置每日闹钟。"
            );
            if control == "alarm" {
                let time = NaiveTime::parse_from_str(req.text("value")?, "%H:%M")
                    .context("每日闹钟时间无效。")?;
                board.request(
                    &format!("ALARM SET {index} {}", time.format("%H:%M")),
                    "OK,ALARM,",
                )?;
            }
            let enabled = if req.flag("enabled") { "ON" } else { "OFF" };
            let response = board.request(&format!("ALARM {enabled} {index}"), "OK,ALARM,")?;
            board.settings()?;
            return Ok(response);
        }
        let (command, prefix): (String, &str) = match control {
            "led" => (format!("LED {}", u8::from(req.flag("value"))), "OK,LED,"),
            "test" => ("ALARM TEST".into(), "OK,ALARM_TEST,"),
            "stop" => ("ALARM STOP".into(), "OK,ALARM_STOP"),
            "keys" => ("KEYS".into(), "OK,KEYS,"),
            "face" => {
                let face = req.integer("value", 0, 3)?;
                ensure!(
                    face != 3 || board.snapshot.supports("DAY"),
                    "当前固件不支持今日课表页面。"
                );
                (format!("FACE SET {face}"), "OK,FACE_SET,")
            }
            "dial" => (
                format!("DIAL SET {}", req.integer("value", 0, 2)?),
                "OK,DIAL,",
            ),
            "font" => (
                format!("FONT SET {}", req.integer("value", 0, 9)?),
                "OK,FONT,",
            ),
            "tone" => (
                format!("TONE SET {}", req.integer("value", 0, 2)?),
                "OK,TONE,",
            ),
            "sound_tick" | "sound_hour" => {
                ensure!(board.snapshot.supports("AUDIO"), "当前固件不支持时钟音效。");
                let bit = if control == "sound_tick" { 1 } else { 2 };
                let sound = (board.snapshot.sound & !bit) | (u8::from(req.flag("value")) * bit);
                (format!("SND SET {sound}"), "OK,SND,")
            }
            "flash" => (
                format!("ALARM FLASH {}", req.integer("value", 0, 3)?),
                "OK,FLASH,",
            ),
            "format" => {
                let format = req.integer("value", 12, 24)?;
                ensure!(format == 12 || format == 24, "时制需为 12 或 24 小时。");
                (format!("DISPLAY {format}"), "OK,DISPLAY,")
            }
            "auto" => {
                let seconds = req.integer("value", 0, 20)?;
                ensure!(
                    [0, 5, 10, 20].contains(&seconds),
                    "轮播间隔需为 0、5、10 或 20 秒。"
                );
                (format!("FACE AUTO {seconds}"), "OK,FACE_AUTO,")
            }
            "query" => {
                let input = req.text("value")?;
                let reply = match input {
                    "INFO" => "INFO,",
                    "GET" => "DATA,",
                    "STATUS" => "STATUS,",
                    "PING" => "OK,PONG,",
                    "FACE GET+" => "OK,FACE_STATE,",
                    "ALARM GET" => "ALARM,",
                    "KEYS" => "OK,KEYS,",
                    _ => bail!("请选择可用的诊断命令。"),
                };
                return board.request(input, reply);
            }
            _ => bail!("未知的板卡设置。"),
        };
        let value = board.request(&command, prefix)?;
        board.sample()?;
        if !matches!(control, "led" | "test" | "stop" | "keys") {
            board.settings()?;
        }
        Ok(value)
    }

    fn imported(&mut self, temporary: bool, result: Result<Book>) -> Result<Value> {
        self.import_running = false;
        let book = result?;
        if temporary {
            self.sample_book = Some(book);
        } else {
            book.save(&self.data.join("courses.json"))?;
            self.book = book;
            self.sample_book = None;
        }
        self.preview(self.book().lead)
    }

    fn remember_lead(&mut self, book: Book) {
        if let Some(sample) = &mut self.sample_book {
            sample.lead = book.lead;
        } else if self.book.lead != book.lead {
            // The board has already been verified.
            match book.save(&self.data.join("courses.json")) {
                Ok(()) => self.book = book,
                Err(error) => event(
                    "log",
                    json!(format!("板卡已写入，保存本机提前量失败：{error}")),
                ),
            }
        }
    }
}

fn emit(value: Value) {
    let mut stdout = io::stdout().lock();
    if serde_json::to_writer(&mut stdout, &value).is_ok() {
        let _ = stdout.write_all(b"\n").and_then(|()| stdout.flush());
    }
}

fn event(name: &str, data: Value) {
    emit(json!({ "event": name, "data": data }));
}

fn reply(id: u64, result: Result<Value>) {
    match result {
        Ok(value) => emit(json!({ "id": id, "ok": true, "result": value })),
        Err(error) => emit(json!({ "id": id, "ok": false, "error": format!("{error:#}") })),
    }
}

fn main() -> Result<()> {
    let argument = std::env::args_os()
        .nth(1)
        .context("启动参数缺少上位机数据目录。")?;
    if argument == "--check-clock" {
        let reference = time_ref::Reference::fetch()?;
        emit(json!({
            "source": reference.source,
            "beijing_time": reference.now().format("%Y-%m-%d %H:%M:%S%.3f").to_string(),
            "rtt_ms": reference.rtt.as_millis(),
        }));
        return Ok(());
    }
    let data = PathBuf::from(argument);
    std::fs::create_dir_all(&data).context("无法创建本机数据目录。")?;
    let book = Book::load(&data.join("courses.json"));
    let weather = Weather::load(&data.join("weather_cache.json"));
    let (sender, receiver) = mpsc::channel();
    let reader = sender.clone();
    thread::spawn(move || {
        for line in io::stdin().lock().lines().map_while(Result::ok) {
            let message = match serde_json::from_str(&line) {
                Ok(req) => Message::Request(req),
                Err(_) => Message::InputError,
            };
            if reader.send(message).is_err() {
                return;
            }
        }
        let _ = reader.send(Message::End);
    });
    let book = book.unwrap_or_else(|error| {
        event("log", json!(format!("{error:#}")));
        Book::default()
    });
    let mut engine = Engine {
        board: None,
        data,
        book,
        sample_book: None,
        weather,
        import_running: false,
        weather_running: false,
        weather_sent: None,
        weather_retry: Instant::now(),
        recording: None,
        failures: 0,
        last_settings: Instant::now(),
        last_schedule: Instant::now(),
        clock: AutoClock::new(),
    };
    event("ready", json!({ "capacity": courses::CAPACITY }));
    engine.state();
    let mut last_poll = Instant::now();
    let interval = Duration::from_millis(450);
    loop {
        let timeout = interval.saturating_sub(last_poll.elapsed());
        match receiver.recv_timeout(timeout) {
            Ok(Message::Request(req)) => {
                let id = req.id;
                let transfer = matches!(req.action.as_str(), "upload_term" | "upload_day" | "upload" | "clear_schedule");
                if transfer {
                    engine.mark("schedule_write_start", json!(req.action));
                }
                let result = engine.handle(req, &sender);
                if transfer {
                    engine.mark("schedule_write_end", json!({ "ok": result.is_ok() }));
                }
                match result {
                    Ok(Some(result)) => reply(id, Ok(result)),
                    Ok(None) => {}
                    Err(error) => reply(id, Err(error)),
                }
            }
            Ok(Message::Imported {
                id,
                temporary,
                result,
            }) => reply(id, engine.imported(temporary, result)),
            Ok(Message::WeatherCities(id, result)) => reply(id, result.map(|places| json!(places))),
            Ok(Message::Weather(id, result)) => {
                engine.weather_running = false;
                match result {
                    Ok(weather) => {
                        if let Err(error) = weather.save(&engine.data.join("weather_cache.json")) {
                            event("log", json!(format!("保存本机天气失败 · {error}")));
                        }
                        engine.weather = Some(weather);
                        engine.state();
                        if let Some(id) = id {
                            reply(id, Ok(Value::Null));
                        }
                    }
                    Err(error) => {
                        if let Some(id) = id {
                            reply(id, Err(error));
                        } else {
                            engine.weather_retry = Instant::now() + Duration::from_secs(60);
                            event("log", json!(format!("自动获取天气稍后重试 · {error:#}")));
                        }
                    }
                }
            }
            Ok(Message::TimeReference(result)) => {
                let attached = engine
                    .board
                    .as_ref()
                    .is_some_and(|board| !board.snapshot.simulated);
                engine.clock.fetched(result, attached);
                engine.state();
            }
            Ok(Message::InputError) => event("log", json!("上位机收到无效请求。")),
            Ok(Message::End) | Err(mpsc::RecvTimeoutError::Disconnected) => break,
            Err(mpsc::RecvTimeoutError::Timeout) => {}
        }
        if last_poll.elapsed() >= interval {
            engine.poll(&sender);
            last_poll = Instant::now();
        }
    }
    engine.finish_recording("app_closed")?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn writes_replaces_and_clears_verified_schedule() -> Result<()> {
        let mut board = Board::connect("DEMO", true)?;
        let values = [courses::minute_key(
            courses::now() + chrono::Duration::hours(1),
        )?];
        assert_eq!(board.upload(&values, false, |_, _| {})?, 1);
        assert!(board.upload(&values, false, |_, _| {}).is_err());
        assert_eq!(board.upload(&values, true, |_, _| {})?, 1);
        assert_eq!(board.refresh_schedule()?, 1);
        assert_eq!(board.upload(&[], true, |_, _| {})?, 0);
        assert_eq!(board.refresh_schedule()?, 0);
        Ok(())
    }
}
