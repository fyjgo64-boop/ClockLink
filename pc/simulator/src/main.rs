#![cfg_attr(windows, windows_subsystem = "windows")]

mod fonts;
#[cfg(test)]
mod input_tests;
mod keil;

use anyhow::{Context, Result, bail, ensure};
use eframe::egui::{self, Color32, RichText, Stroke, Vec2};
use fonts::{DEFAULT_FONT, FONT_NAMES};
use keil::{
    FRAME_INTERVAL_MS, Keil, LIVE_STEP_LIMIT_MS, LOAD_FORECAST, REBOOT, SET_AUTO, SET_DIAL, SET_FONT,
    SET_FORMAT, SET_TIME, SET_TONE, Snapshot, TEST_RING,
};
use serde::Deserialize;
use std::collections::VecDeque;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::mpsc::{self, Receiver, Sender, TryRecvError};
use std::time::{Duration, Instant};

const PROJECT: &str = "firmware/stm32/MDK-ARM/clock_sim.uvprojx";
const FACES: [&str; 3] = ["主时钟", "天气", "闹钟列表"];
const DIALS: [&str; 3] = ["经典翻页", "信息窗", "三针石英"];
const MODES: [&str; 7] = [
    "正常",
    "调时 · 小时",
    "调时 · 分钟",
    "闹钟 · 小时",
    "闹钟 · 分钟",
    "响铃",
    "调时 · 秒",
];
const AC: Color32 = Color32::from_rgb(138, 237, 204);
const SCREEN: Color32 = Color32::from_rgb(5, 14, 18);
const MUTED: Color32 = Color32::from_rgb(151, 166, 173);
const EDGE: Color32 = Color32::from_rgb(57, 69, 74);
const RTC_ENTRY: &str = "rtc-time-entry";
const NUMBER_KEYS: [egui::Key; 6] = [
    egui::Key::Num1,
    egui::Key::Num2,
    egui::Key::Num3,
    egui::Key::Num4,
    egui::Key::Num5,
    egui::Key::Num6,
];
const PLAYBACK_DELAY: Duration = Duration::from_millis(210);
const MIN_PLAYBACK_INTERVAL: Duration = Duration::from_millis(16);
const STALE_FRAME_AGE: Duration = Duration::from_millis(180);

#[derive(Clone, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
enum Action {
    Advance {
        ms: u32,
    },
    Key {
        key: u8,
        #[serde(default = "tap")]
        hold_ms: u32,
    },
    Buttons {
        mask: u8,
        ms: u32,
    },
    SetTime {
        hour: u8,
        minute: u8,
        second: u8,
    },
    SetFormat {
        hours: u8,
    },
    SetAuto {
        seconds: u8,
    },
    SetFont {
        font: u8,
    },
    SetDial {
        dial: u8,
    },
    SetTone {
        tone: u8,
    },
    Weather,
    TestRing,
    Reboot,
    #[serde(skip)]
    ShowKeil,
    #[serde(skip)]
    SetButtons {
        mask: u8,
        at: Instant,
    },
}

fn tap() -> u32 {
    80
}

impl Action {
    fn stimulus(&self) -> Result<(u32, u32)> {
        Ok(match *self {
            Self::SetTime {
                hour,
                minute,
                second,
            } => {
                ensure!(
                    hour < 24 && minute < 60 && second < 60,
                    "请输入有效的 24 小时时间"
                );
                (
                    SET_TIME,
                    u32::from(hour) * 3600 + u32::from(minute) * 60 + u32::from(second),
                )
            }
            Self::Weather => (LOAD_FORECAST, 0),
            Self::SetFormat { hours } => {
                ensure!(matches!(hours, 12 | 24), "时制为 12 或 24 小时");
                (SET_FORMAT, u32::from(hours))
            }
            Self::SetAuto { seconds } => {
                ensure!(
                    matches!(seconds, 0 | 5 | 10 | 20),
                    "轮播间隔为 0、5、10 或 20 秒"
                );
                (SET_AUTO, u32::from(seconds))
            }
            Self::SetFont { font } => {
                ensure!(usize::from(font) < FONT_NAMES.len(), "OLED 字体编号无效");
                (SET_FONT, u32::from(font))
            }
            Self::SetDial { dial } => {
                ensure!(usize::from(dial) < DIALS.len(), "主表盘编号无效");
                (SET_DIAL, u32::from(dial))
            }
            Self::SetTone { tone } => {
                ensure!(tone < 3, "闹钟铃声编号无效");
                (SET_TONE, u32::from(tone))
            }
            Self::TestRing => (TEST_RING, 0),
            Self::Reboot => (REBOOT, 0),
            _ => (0, 0),
        })
    }
}

#[cfg(windows)]
fn registry_keil() -> Option<PathBuf> {
    use std::os::windows::process::CommandExt;
    let result = std::process::Command::new("reg.exe")
        .creation_flags(0x0800_0000)
        .args([
            "query",
            r"HKLM\SOFTWARE\Keil\Products\MDK",
            "/v",
            "Path",
            "/reg:32",
        ])
        .output()
        .ok()?;
    let text = String::from_utf8_lossy(&result.stdout);
    let entry = text
        .lines()
        .find_map(|line| line.split_once("REG_SZ"))?
        .1
        .trim();
    Some(Path::new(entry).parent()?.join("UV4/UV4.exe"))
}

#[cfg(not(windows))]
fn registry_keil() -> Option<PathBuf> {
    None
}

fn default_keil() -> Option<PathBuf> {
    std::env::var_os("CLOCKLINK_UV4")
        .map(PathBuf::from)
        .into_iter()
        .chain(registry_keil())
        .chain([
            PathBuf::from(r"C:\Keil_v5\UV4\UV4.exe"),
            PathBuf::from(r"D:\Keil_v5\UV4\UV4.exe"),
        ])
        .find(|path| path.is_file())
}

fn default_project() -> Option<PathBuf> {
    let executable = std::env::current_exe().ok()?;
    let cwd = std::env::current_dir().ok()?;
    executable
        .ancestors()
        .chain(cwd.ancestors())
        .map(|dir| dir.join(PROJECT))
        .find(|path| path.is_file())
}

fn headless(uv4: &Path, project: &Path, script: &Path, output: &Path) -> Result<()> {
    let actions: Vec<Action> =
        serde_json::from_slice(&std::fs::read(script)?).context("读取 DSH 交互脚本")?;
    let mut sim = Keil::launch(uv4, project)?;
    let mut trace = Vec::with_capacity(actions.len());
    for action in actions {
        let snapshot = match action {
            Action::Key { key, hold_ms } => {
                ensure!(
                    (1..=6).contains(&key) && (40..=10_000).contains(&hold_ms),
                    "键号须为 1–6，按下时长须为 40–10000 毫秒"
                );
                sim.step(hold_ms, 1 << (key - 1), 0, 0)?;
                sim.step(80, 0, 0, 0)?
            }
            Action::Buttons { mask, ms } => sim.step(ms, u32::from(mask), 0, 0)?,
            Action::Advance { ms } => sim.step(ms, 0, 0, 0)?,
            _ => {
                let (command, argument) = action.stimulus()?;
                sim.step(220, 0, command, argument)?
            }
        };
        let mut item = serde_json::to_value(&snapshot)?;
        let pixels: String = snapshot
            .pixels
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        item["pages_hex"] = pixels.into();
        trace.push(item);
    }
    let document = serde_json::json!({"engine":"Keil µVision","pid":sim.pid,"uvsock":sim.version,"actions":trace});
    std::fs::write(output, serde_json::to_vec_pretty(&document)?)?;
    Ok(())
}

enum Event {
    Connected { pid: u32, version: u32 },
    Frame(Box<Snapshot>, Vec<TimedFrame>),
    Failure(String),
}

struct TimedFrame {
    due: Instant,
    pixels: [u8; 1024],
}

fn due_frame(pending: &mut VecDeque<TimedFrame>, now: Instant) -> Option<TimedFrame> {
    // Catch up in order after a late debugger reply. If the window spent a
    // long time asleep, skip expired frames before resuming this cadence.
    while pending.len() > 1
        && pending
            .front()
            .is_some_and(|frame| now.saturating_duration_since(frame.due) > STALE_FRAME_AGE)
    {
        pending.pop_front();
    }
    if pending.front()?.due > now {
        return None;
    }
    let frame = pending.pop_front();
    if let Some(next) = pending.front_mut() {
        next.due = next.due.max(now + MIN_PLAYBACK_INTERVAL);
    }
    frame
}

fn live(
    uv4: PathBuf,
    project: PathBuf,
    requests: Receiver<Action>,
    events: &Sender<Event>,
    ctx: &egui::Context,
) -> Result<()> {
    let mut sim = Keil::launch(&uv4, &project)?;
    let _ = sim.show_window(false);
    events.send(Event::Connected {
        pid: sim.pid,
        version: sim.version,
    })?;
    ctx.request_repaint();
    let mut queue = VecDeque::new();
    let mut button_edges = VecDeque::new();
    let mut buttons = 0u8;
    let mut stamp = Instant::now();
    let mut last_frame = 0;
    loop {
        let now = Instant::now();
        loop {
            match requests.try_recv() {
                Ok(Action::SetButtons { mask, at }) => button_edges.push_back((at, mask)),
                Ok(action) => queue.push_back(action),
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => return Ok(()),
            }
        }
        let elapsed = now.saturating_duration_since(stamp).as_millis() as u32;
        if elapsed < FRAME_INTERVAL_MS {
            std::thread::sleep(Duration::from_millis(u64::from(
                FRAME_INTERVAL_MS - elapsed,
            )));
            continue;
        }
        let (mut cmd, mut arg) = (0, 0);
        let mut delta = elapsed.min(LIVE_STEP_LIMIT_MS);
        // Split the emulated time at each input edge so Keil sees the physical hold duration.
        while let Some(&(at, mask)) = button_edges.front() {
            let until_edge = at.saturating_duration_since(stamp).as_millis() as u32;
            if until_edge > 0 {
                delta = delta.min(until_edge);
                break;
            }
            buttons = mask;
            button_edges.pop_front();
        }
        if let Some(action) = queue.pop_front() {
            match action {
                Action::ShowKeil => sim.show_window(true)?,
                _ => (cmd, arg) = action.stimulus()?,
            }
        }
        stamp += Duration::from_millis(u64::from(delta));
        let (snapshot, video) = sim.step_video(delta, u32::from(buttons), cmd, arg, last_frame)?;
        last_frame = snapshot.frames;
        let deadline = stamp + PLAYBACK_DELAY;
        let video = video
            .into_iter()
            .map(|frame| TimedFrame {
                due: deadline
                    - Duration::from_millis(u64::from(
                        snapshot.tick_ms.wrapping_sub(frame.tick_ms),
                    )),
                pixels: frame.pixels,
            })
            .collect();
        events.send(Event::Frame(Box::new(snapshot), video))?;
        ctx.request_repaint();
    }
}

struct Panel {
    path: String,
    project: Option<PathBuf>,
    requests: Option<Sender<Action>>,
    events: Option<Receiver<Event>>,
    worker: Option<std::thread::JoinHandle<()>>,
    snapshot: Option<Box<Snapshot>>,
    pixels: Option<egui::TextureHandle>,
    video: VecDeque<TimedFrame>,
    keyboard_buttons: u8,
    pointer_button: u8,
    buttons: u8,
    connection: Option<(u32, u32)>,
    error: Option<String>,
    time: String,
}

impl Panel {
    fn connect(&mut self, ctx: &egui::Context) {
        let Some(project) = self.project.clone() else {
            return;
        };
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
        let uv4 = PathBuf::from(self.path.trim().trim_matches('"'));
        let (tx, rx) = mpsc::channel();
        let (ev, incoming) = mpsc::channel();
        self.requests = Some(tx);
        self.events = Some(incoming);
        self.connection = None;
        self.error = None;
        self.snapshot = None;
        self.pixels = None;
        self.video.clear();
        self.keyboard_buttons = 0;
        self.pointer_button = 0;
        self.buttons = 0;
        let ctx = ctx.clone();
        self.worker = Some(std::thread::spawn(move || {
            if let Err(error) = live(uv4, project, rx, &ev, &ctx) {
                let _ = ev.send(Event::Failure(format!("{error:#}")));
                ctx.request_repaint();
            }
        }));
    }

    fn push(&self, action: Action) {
        if let Some(tx) = &self.requests {
            let _ = tx.send(action);
        }
    }

    fn update_buttons(&mut self, ctx: &egui::Context, pointer_target: u8) {
        let connected = self.connection.is_some() && self.snapshot.is_some();
        let entering_time = ctx.memory(|memory| memory.has_focus(egui::Id::new(RTC_ENTRY)));
        ctx.input(|input| {
            if !connected || !input.focused {
                self.keyboard_buttons = 0;
                self.pointer_button = 0;
                return;
            }
            if entering_time {
                self.keyboard_buttons = 0;
            } else {
                for event in &input.events {
                    if let egui::Event::Key {
                        key,
                        pressed,
                        repeat: false,
                        ..
                    } = event
                        && let Some(i) = NUMBER_KEYS.iter().position(|number| number == key)
                    {
                        let bit = 1u8 << i;
                        if *pressed {
                            self.keyboard_buttons |= bit;
                        } else {
                            self.keyboard_buttons &= !bit;
                        }
                    }
                }
            }
            // Keep the original button pressed through drag-off until the primary button is released.
            if !input.pointer.primary_down() {
                self.pointer_button = 0;
            } else if input.pointer.primary_pressed() {
                self.pointer_button = pointer_target;
            }
        });
        let mask = self.keyboard_buttons | self.pointer_button;
        if mask != self.buttons {
            self.buttons = mask;
            self.push(Action::SetButtons {
                mask,
                at: Instant::now(),
            });
        }
    }

    fn time(&self, hour: u8, minute: u8, second: u8) {
        self.push(Action::SetTime {
            hour,
            minute,
            second,
        });
    }

    fn update_events(&mut self, ctx: &egui::Context) {
        let mut disconnected = false;
        if let Some(rx) = &self.events {
            while let Ok(event) = rx.try_recv() {
                match event {
                    Event::Connected { pid, version } => self.connection = Some((pid, version)),
                    Event::Failure(error) => {
                        self.error = Some(error);
                        self.connection = None;
                        self.requests = None;
                        disconnected = true;
                    }
                    Event::Frame(frame, video) => {
                        if !frame.accepted {
                            self.error = Some("固件当前状态无法执行该操作".into());
                        }
                        let help_changed = self
                            .snapshot
                            .as_ref()
                            .is_some_and(|previous| frame.help != previous.help);
                        if help_changed || (frame.help && !video.is_empty()) {
                            // Help follows the latest committed OLED frame on either edge.
                            self.video.clear();
                            self.video.push_back(TimedFrame {
                                due: Instant::now(),
                                pixels: frame.pixels,
                            });
                        } else {
                            self.video.extend(video);
                        }
                        self.snapshot = Some(frame);
                    }
                }
            }
        }
        if disconnected {
            self.events = None;
        }
        let now = Instant::now();
        let frame = due_frame(&mut self.video, now);
        if let Some(next) = self.video.front() {
            ctx.request_repaint_after(next.due.saturating_duration_since(now));
        }
        let Some(frame) = frame else { return };
        let pixels = (0..8192)
            .map(|i| {
                let (x, y) = (i % 128, i / 128);
                if frame.pixels[(y / 8) * 128 + x] & (1 << (y % 8)) != 0 {
                    AC
                } else {
                    SCREEN
                }
            })
            .collect();
        let image = egui::ColorImage::new([128, 64], pixels);
        if let Some(texture) = &mut self.pixels {
            texture.set(image, egui::TextureOptions::NEAREST);
        } else {
            self.pixels = Some(ctx.load_texture("SSD1306", image, egui::TextureOptions::NEAREST));
        }
    }
}

impl Drop for Panel {
    fn drop(&mut self) {
        self.requests.take();
        self.events.take();
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

impl eframe::App for Panel {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.update_events(ctx);
        let mut pointer_target = 0;
        egui::CentralPanel::default().show(ctx, |ui| {
            ui.add_space(3.0);
            ui.horizontal(|ui| {
                ui.label(RichText::new("ClockLink 电子钟仿真").size(26.0).strong());
                if let Some((pid, version)) = self.connection {
                    ui.label(
                        RichText::new(format!(
                            "Keil µVision · PID {pid} · UVSOCK {}.{:02}",
                            version / 100,
                            version % 100
                        ))
                        .color(AC),
                    );
                    if ui.small_button("查看 Keil").clicked() {
                        self.push(Action::ShowKeil);
                    }
                }
            });
            ui.add_space(8.0);
            if self.connection.is_none() {
                ui.label("Keil 安装目录中的 UV4.exe");
                ui.horizontal(|ui| {
                    ui.add(egui::TextEdit::singleline(&mut self.path).desired_width(570.0));
                    if ui
                        .add_enabled(
                            self.events.is_none()
                                && self.project.is_some()
                                && !self.path.is_empty(),
                            egui::Button::new("启动仿真"),
                        )
                        .clicked()
                    {
                        self.connect(ctx);
                    }
                });
                if self.events.is_some() {
                    ui.label("正在启动 Keil 并加载交互工程…");
                }
                if self.project.is_none() {
                    ui.label("请在解压后的 ClockLink 工程目录运行仿真器。");
                }
            }
            if let Some(error) = &self.error {
                ui.colored_label(Color32::LIGHT_RED, error);
            }
            ui.separator();
            egui::ScrollArea::vertical()
                .auto_shrink([false, false])
                .show(ui, |ui| {
                    ui.horizontal_top(|ui| {
                        let width = (ui.available_width() - 240.0).max(390.0);
                        ui.allocate_ui_with_layout(
                            Vec2::new(width, 0.0),
                            egui::Layout::top_down(egui::Align::Min),
                            |ui| {
                                ui.label(RichText::new("SSD1306 · 128×64").color(MUTED));
                                let ppp = ctx.pixels_per_point();
                                let scale = (width * ppp / 128.0).floor().clamp(2.0, 6.0) / ppp;
                                let size = Vec2::new(128.0 * scale, 64.0 * scale);
                                egui::Frame::new()
                                    .fill(SCREEN)
                                    .stroke(Stroke::new(1.0_f32, EDGE))
                                    .inner_margin(egui::Margin::same(6))
                                    .show(ui, |ui| {
                                        if let Some(pixels) = &self.pixels {
                                            ui.image((pixels.id(), size));
                                        } else {
                                            ui.allocate_space(size);
                                        }
                                    });
                                ui.add_space(8.0);
                                ui.add_enabled_ui(
                                    self.snapshot.is_some() && self.connection.is_some(),
                                    |ui| {
                                        ui.horizontal_top(|ui| {
                                            let state = self.snapshot.as_deref();
                                            let editing = state.is_some_and(Snapshot::editing);
                                            let alarm_list =
                                                state.is_some_and(|s| s.face == 2 && s.mode == 0);
                                            let weather =
                                                state.is_some_and(|s| s.face == 1 && s.mode == 0);
                                            let forecast = weather
                                                && state.is_some_and(|s| s.forecast && s.forecast_day < 7);
                                            let mode = state.map_or(0, |s| s.mode);
                                            let labels = if mode == 5 {
                                                [
                                                    "K1 止铃",
                                                    "K2 止铃",
                                                    "K3 止铃",
                                                    "K4 止铃",
                                                    "K5 止铃",
                                                    "K6 帮助",
                                                ]
                                            } else {
                                                let confirm = match mode {
                                                    4 | 6 => "K1 保存",
                                                    1..=3 => "K1 下一步",
                                                    _ if alarm_list => "K1 设铃",
                                                    _ => "K1 调时",
                                                };
                                                let back = match mode {
                                                    2 | 4 | 6 => "K5 上一步",
                                                    1 | 3 => "K5 —",
                                                    _ if forecast => "K5 当前",
                                                    _ if weather && state.is_some_and(|s| s.forecast) => "K5 预报",
                                                    _ if weather => "K5 —",
                                                    _ => "K5 开关",
                                                };
                                                [
                                                    confirm,
                                                    if editing { "K2 取消" } else { "K2 切页" },
                                                    if alarm_list {
                                                        "K3 下移"
                                                    } else if forecast {
                                                        "K3 后一天"
                                                    } else if weather {
                                                        "K3 —"
                                                    } else if editing {
                                                        "K3 ＋"
                                                    } else {
                                                        "K3 中文"
                                                    },
                                                    if alarm_list {
                                                        "K4 上移"
                                                    } else if forecast {
                                                        "K4 前一天"
                                                    } else if weather {
                                                        "K4 —"
                                                    } else if editing {
                                                        "K4 −"
                                                    } else {
                                                        "K4 英文"
                                                    },
                                                    back,
                                                    "K6 帮助",
                                                ]
                                            };
                                            egui::Grid::new("physical_keys").num_columns(2).show(
                                                ui,
                                                |ui| {
                                                    for (i, label) in labels.into_iter().enumerate()
                                                    {
                                                        let key_bit = 1u8 << i;
                                                        let button =
                                                            ui.add_sized(
                                                                [84.0, 26.0],
                                                                egui::Button::new(label)
                                                                    .sense(
                                                                        egui::Sense::click_and_drag(
                                                                        ),
                                                                    )
                                                                    .selected(
                                                                        self.buttons & key_bit != 0,
                                                                    ),
                                                            );
                                                        if button.is_pointer_button_down_on() {
                                                            pointer_target = key_bit;
                                                        }
                                                        if i % 2 == 1 {
                                                            ui.end_row();
                                                        }
                                                    }
                                                },
                                            );
                                            ui.vertical(|ui| {
                                                ui.label(
                                                    RichText::new("鼠标或数字键 1–6，按住保持")
                                                        .color(MUTED),
                                                );
                                                let instruction = if alarm_list {
                                                    "K3／K4 选组，K1 设铃"
                                                } else if editing {
                                                    "K3／K4 按住连续加减"
                                                } else {
                                                    "长按 K1 约 1 秒恢复 RTC"
                                                };
                                                ui.label(RichText::new(instruction).color(MUTED));
                                                ui.label(
                                                    RichText::new("按住 K6 查看帮助").color(MUTED),
                                                );
                                            });
                                        });
                                    },
                                );
                            },
                        );
                        ui.add_space(4.0);
                        ui.vertical(|ui| {
                            if let Some(s) = &self.snapshot {
                                ui.label(
                                    RichText::new(format!(
                                        "{:02}:{:02}:{:02}",
                                        s.hour, s.minute, s.second
                                    ))
                                    .monospace()
                                    .size(28.0)
                                    .color(AC),
                                );
                                ui.label(format!(
                                    "{} · {}",
                                    FACES.get(s.face as usize).unwrap_or(&"?"),
                                    MODES.get(s.mode as usize).unwrap_or(&"?")
                                ));
                                let mut hours = s.format;
                                egui::ComboBox::from_id_salt("clock_format")
                                    .selected_text(format!("{hours} 小时制"))
                                    .show_ui(ui, |ui| {
                                        ui.selectable_value(&mut hours, 12, "12 小时制");
                                        ui.selectable_value(&mut hours, 24, "24 小时制");
                                    });
                                if hours != s.format {
                                    self.push(Action::SetFormat { hours });
                                }
                                let mut dial = s.dial.min(DIALS.len() as u8 - 1);
                                ui.label("主表盘样式");
                                egui::ComboBox::from_id_salt("oled_dial")
                                    .selected_text(DIALS[usize::from(dial)])
                                    .show_ui(ui, |ui| {
                                        for (id, name) in DIALS.into_iter().enumerate() {
                                            ui.selectable_value(&mut dial, id as u8, name);
                                        }
                                    });
                                if dial != s.dial {
                                    self.push(Action::SetDial { dial });
                                }
                                let mut font = s.font;
                                ui.label("OLED 字体");
                                egui::ComboBox::from_id_salt("oled_font")
                                    .selected_text(
                                        FONT_NAMES
                                            .get(usize::from(font))
                                            .copied()
                                            .unwrap_or(FONT_NAMES[DEFAULT_FONT]),
                                    )
                                    .show_ui(ui, |ui| {
                                        for (id, &name) in FONT_NAMES.iter().enumerate() {
                                            ui.selectable_value(&mut font, id as u8, name);
                                        }
                                    });
                                if font != s.font {
                                    self.push(Action::SetFont { font });
                                }
                                ui.label(if s.manual { "临时时间" } else { "DS1302" });
                                if s.editing() {
                                    let draft = if s.editing_clock() {
                                        format!(
                                            "{:02}:{:02}:{:02}",
                                            s.draft_hour, s.draft_minute, s.draft_second
                                        )
                                    } else {
                                        format!("{:02}:{:02}", s.draft_hour, s.draft_minute)
                                    };
                                    ui.label(format!("草稿 {draft}"));
                                }
                                if s.ring != 0 {
                                    ui.colored_label(AC, format!("响铃 {} 秒", s.remaining));
                                }
                                ui.horizontal(|ui| {
                                    ui.colored_label(
                                        if s.led & 1 != 0 { AC } else { MUTED },
                                        "● LED1",
                                    );
                                    ui.colored_label(
                                        if s.led & 2 != 0 { AC } else { MUTED },
                                        "● LED2",
                                    );
                                    ui.colored_label(if s.buzzer { AC } else { MUTED }, "● 蜂鸣器");
                                });
                                ui.separator();
                                for (i, alarm) in s.alarms.iter().enumerate() {
                                    let label = format!(
                                        "{}   {:02}:{:02}   {}",
                                        i + 1,
                                        alarm.hour,
                                        alarm.minute,
                                        if alarm.enabled { "开" } else { "关" }
                                    );
                                    ui.colored_label(
                                        if i == s.selected as usize { AC } else { MUTED },
                                        label,
                                    );
                                }
                                ui.add_space(5.0);
                                ui.label(match s.storage {
                                    1 => "W25Q16 已提交",
                                    2 => "W25Q16 回读失败",
                                    _ => "W25Q16 待保存",
                                });
                                let mut seconds = s.auto_seconds;
                                let auto_label = |seconds| {
                                    if seconds == 0 {
                                        "轮播关闭".into()
                                    } else {
                                        format!("{seconds} 秒轮播")
                                    }
                                };
                                egui::ComboBox::from_id_salt("auto_rotate")
                                    .selected_text(auto_label(seconds))
                                    .show_ui(ui, |ui| {
                                        for interval in [0, 5, 10, 20] {
                                            ui.selectable_value(
                                                &mut seconds,
                                                interval,
                                                auto_label(interval),
                                            );
                                        }
                                    });
                                if seconds != s.auto_seconds {
                                    self.push(Action::SetAuto { seconds });
                                }
                            }
                        });
                    });
                    ui.add_space(7.0);
                    ui.separator();
                    ui.add_enabled_ui(self.snapshot.is_some() && self.connection.is_some(), |ui| {
                        ui.horizontal_wrapped(|ui| {
                            if ui.button("12:59:58").clicked() {
                                self.time(12, 59, 58);
                            }
                            if ui.button("23:59:58").clicked() {
                                self.time(23, 59, 58);
                            }
                            ui.add(
                                egui::TextEdit::singleline(&mut self.time)
                                    .id(egui::Id::new(RTC_ENTRY))
                                    .desired_width(82.0)
                                    .hint_text("时:分:秒"),
                            );
                            if ui.button("写入 RTC").clicked() {
                                let values: Vec<_> =
                                    self.time.split(':').map(str::parse::<u8>).collect();
                                match values.as_slice() {
                                    [Ok(h), Ok(m), Ok(s)] if *h < 24 && *m < 60 && *s < 60 => {
                                        self.error = None;
                                        self.time(*h, *m, *s);
                                    }
                                    _ => {
                                        self.error = Some("请输入时:分:秒，例如 07:29:58。".into())
                                    }
                                }
                            }
                            if ui.button("试铃").clicked() {
                                self.push(Action::TestRing);
                            }
                            if ui.button("注入七天预报").clicked() {
                                self.push(Action::Weather);
                            }
                            if ui.button("模拟重启").clicked() {
                                self.push(Action::Reboot);
                            }
                        });
                    });
                });
        });
        self.update_buttons(ctx, pointer_target);
    }
}

fn gui(uv4: Option<PathBuf>, project: Option<PathBuf>) -> Result<()> {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([985.0, 580.0])
            .with_min_inner_size([745.0, 600.0]),
        ..Default::default()
    };
    eframe::run_native(
        "ClockLink · Keil µVision",
        options,
        Box::new(move |cc| {
            let mut style = egui::Style::default();
            style.visuals = egui::Visuals::dark();
            style.visuals.panel_fill = Color32::from_rgb(21, 29, 32);
            style.spacing.item_spacing = Vec2::new(8.0, 7.0);
            for font in style.text_styles.values_mut() {
                font.size += 1.5;
            }
            cc.egui_ctx.set_theme(egui::Theme::Dark);
            cc.egui_ctx.set_style_of(egui::Theme::Dark, style);
            let windows = std::env::var_os("WINDIR").unwrap_or_else(|| r"C:\Windows".into());
            let directory = Path::new(&windows).join("Fonts");
            if let Some(font) = ["msyh.ttc", "simhei.ttf", "simsun.ttc"]
                .into_iter()
                .find_map(|name| std::fs::read(directory.join(name)).ok())
            {
                let mut fonts = egui::FontDefinitions::default();
                fonts
                    .font_data
                    .insert("cjk".into(), Arc::new(egui::FontData::from_owned(font)));
                fonts
                    .families
                    .entry(egui::FontFamily::Proportional)
                    .or_default()
                    .push("cjk".into());
                cc.egui_ctx.set_fonts(fonts);
            }
            let mut panel = Panel {
                path: uv4
                    .map(|p| p.to_string_lossy().into_owned())
                    .unwrap_or_default(),
                project,
                requests: None,
                events: None,
                worker: None,
                snapshot: None,
                pixels: None,
                video: VecDeque::new(),
                keyboard_buttons: 0,
                pointer_button: 0,
                buttons: 0,
                connection: None,
                error: None,
                time: "07:29:58".into(),
            };
            if !panel.path.is_empty() {
                panel.connect(&cc.egui_ctx);
            }
            Ok(Box::new(panel))
        }),
    )
    .map_err(|err| anyhow::anyhow!("{err}"))?;
    Ok(())
}

fn run() -> Result<()> {
    let mut args = std::env::args_os().skip(1);
    let (mut uv4, mut project, mut script, mut output) = (None, None, None, None);
    while let Some(flag) = args.next() {
        let value = PathBuf::from(args.next().context("命令行参数缺少路径")?);
        match flag.to_str() {
            Some("--uv4") => uv4 = Some(value),
            Some("--project") => project = Some(value),
            Some("--script") => script = Some(value),
            Some("--output") => output = Some(value),
            _ => bail!("未知参数 {flag:?}"),
        }
    }
    let uv4 = uv4.or_else(default_keil);
    let project = project.or_else(default_project);
    if let Some(script) = script {
        let path = output.context("脚本模式需要 --output 路径")?;
        let result = (|| {
            headless(
                &uv4.context("找不到 Keil UV4.exe，请指定 --uv4")?,
                &project.context("找不到 clock_sim.uvprojx")?,
                &script,
                &path,
            )
        })();
        if let Err(error) = &result {
            let _ = std::fs::write(
                &path,
                serde_json::json!({"error":format!("{error:#}")}).to_string(),
            );
        }
        return result;
    }
    gui(uv4, project)
}

fn main() {
    if let Err(error) = run() {
        eprintln!("{error:#}");
        std::process::exit(1);
    }
}
