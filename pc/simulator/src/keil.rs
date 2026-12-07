//! µVision Socket Interface, using the documented UVSOCK packet layout.
use anyhow::{Context, Result, bail, ensure};
use serde::Serialize;
use std::io::{Read, Write};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::path::Path;
use std::process::{Child, Command};
use std::thread;
use std::time::{Duration, Instant};

const VERSION: u32 = 1;
const HIDE_WINDOW: u32 = 4;
const SHOW_WINDOW: u32 = 5;
const DEBUG_STATUS: u32 = 0x2004;
const CALC_EXPRESSION: u32 = 0x200a;
const READ_MEMORY: u32 = 0x200b;
const WRITE_MEMORY: u32 = 0x200c;
const RESPONSE: u32 = 0x3000;
const SRAM: std::ops::Range<u32> = 0x2000_0000..0x2000_5000;
const OUTPUT_SIZE: usize = 1088;
const VIDEO_FRAME_SIZE: usize = 1032;
const VIDEO_CAPACITY: u32 = 8;
const VIDEO_OUTPUT_SIZE: usize = OUTPUT_SIZE + VIDEO_CAPACITY as usize * VIDEO_FRAME_SIZE;
const MAGIC: u32 = 0x434c_4b58;

pub const FRAME_INTERVAL_MS: u32 = 28;
pub const LIVE_STEP_LIMIT_MS: u32 = (VIDEO_CAPACITY - 1) * FRAME_INTERVAL_MS;

pub const SET_TIME: u32 = 1;
pub const TEST_RING: u32 = 2;
pub const LOAD_FORECAST: u32 = 3;
pub const REBOOT: u32 = 4;
pub const SET_FORMAT: u32 = 5;
pub const SET_AUTO: u32 = 6;
pub const SET_FONT: u32 = 7;
pub const SET_TONE: u32 = 8;
pub const SET_DIAL: u32 = 9;

#[derive(Clone, Copy, Serialize)]
pub struct Alarm {
    pub enabled: bool,
    pub hour: u8,
    pub minute: u8,
}

#[derive(Clone, Serialize)]
pub struct Snapshot {
    pub tick_ms: u32,
    pub frames: u32,
    pub hour: u8,
    pub minute: u8,
    pub second: u8,
    pub face: u8,
    pub mode: u8,
    pub selected: u8,
    pub format: u8,
    pub ring: u8,
    pub draft_hour: u8,
    pub draft_minute: u8,
    pub draft_second: u8,
    pub manual: bool,
    pub auto_seconds: u8,
    pub remaining: u8,
    pub led: u8,
    pub buzzer: bool,
    pub storage: u8,
    pub forecast: bool,
    pub forecast_day: u8,
    pub accepted: bool,
    pub help: bool,
    pub buttons: u8,
    pub font: u8,
    pub dial: u8,
    pub english: bool,
    pub tone: u8,
    pub buzzer_period: u16,
    pub aperture: [u8; 4],
    pub alarms: [Alarm; 5],
    #[serde(skip)]
    pub pixels: [u8; 1024],
}

impl Snapshot {
    pub fn editing(&self) -> bool {
        matches!(self.mode, 1..=4 | 6)
    }

    pub fn editing_clock(&self) -> bool {
        matches!(self.mode, 1 | 2 | 6)
    }

    fn decode(data: &[u8]) -> Result<Self> {
        let alarms = std::array::from_fn(|i| Alarm {
            enabled: data[40 + 3 * i] != 0,
            hour: data[41 + 3 * i],
            minute: data[42 + 3 * i],
        });
        Ok(Self {
            tick_ms: word(data, 8),
            frames: word(data, 12),
            hour: data[16],
            minute: data[17],
            second: data[18],
            face: data[19],
            mode: data[20],
            selected: data[21],
            format: data[22],
            ring: data[23],
            draft_hour: data[24],
            draft_minute: data[25],
            draft_second: data[35],
            manual: data[26] != 0,
            auto_seconds: data[27],
            remaining: data[28],
            led: data[29],
            buzzer: data[30] != 0,
            storage: data[31],
            forecast: data[32] != 0,
            forecast_day: data[32].saturating_sub(1),
            accepted: data[33] != 0,
            help: data[34] != 0,
            buttons: data[55],
            font: data[1080] & 0x0f,
            dial: (data[1080] >> 4) & 0x03,
            english: data[1080] & 0x40 != 0,
            tone: data[1081],
            buzzer_period: u16::from_le_bytes([data[1082], data[1083]]),
            aperture: data[36..40].try_into()?,
            alarms,
            pixels: data[56..1080].try_into()?,
        })
    }
}

pub struct VideoFrame {
    pub tick_ms: u32,
    pub pixels: [u8; 1024],
}

fn word(bytes: &[u8], offset: usize) -> u32 {
    u32::from_le_bytes(bytes[offset..offset + 4].try_into().unwrap())
}

fn packet(operation: u32, data: &[u8]) -> Vec<u8> {
    let mut bytes = Vec::with_capacity(data.len() + 32);
    bytes.extend_from_slice(&((data.len() + 32) as u32).to_le_bytes());
    bytes.extend_from_slice(&operation.to_le_bytes());
    bytes.extend_from_slice(&(data.len() as u32).to_le_bytes());
    bytes.extend_from_slice(&[0; 20]);
    bytes.extend_from_slice(data);
    bytes
}

fn response(stream: &mut TcpStream, operation: u32) -> Result<Vec<u8>> {
    loop {
        let mut header = [0; 32];
        stream.read_exact(&mut header).context("读取 Keil UVSOCK")?;
        let length = word(&header, 8) as usize;
        ensure!(
            length <= 32736 && word(&header, 0) as usize == length + 32,
            "Keil 数据包长度错误"
        );
        let mut data = vec![0; length];
        stream.read_exact(&mut data)?;
        if word(&header, 4) == RESPONSE && length >= 8 && word(&data, 0) == operation {
            let status = word(&data, 4);
            if status != 0 {
                let reason = String::from_utf8_lossy(data.get(24..).unwrap_or_default());
                bail!(
                    "Keil 命令 0x{operation:04X} 返回 {status} {}",
                    reason.trim_end_matches('\0')
                );
            }
            return Ok(data.split_off(8));
        }
    }
}

fn request(stream: &mut TcpStream, operation: u32, data: &[u8]) -> Result<Vec<u8>> {
    stream.write_all(&packet(operation, data))?;
    response(stream, operation)
}

fn address(stream: &mut TcpStream, symbol: &str) -> Result<u32> {
    let mut expression = vec![0; 12];
    expression.extend_from_slice(&((symbol.len() + 2) as u32).to_le_bytes());
    expression.push(b'&');
    expression.extend_from_slice(symbol.as_bytes());
    expression.push(0);
    let reply = request(stream, CALC_EXPRESSION, &expression)?;
    ensure!(reply.len() >= 12, "Keil 未返回 {symbol} 的地址");
    let value = word(&reply, 4);
    ensure!(
        SRAM.contains(&value),
        "{symbol} 的地址超出 STM32F103C8 SRAM"
    );
    Ok(value)
}

fn memory(address: u32, count: usize, value: &[u8]) -> Vec<u8> {
    // AMEM address, length, and two unused error fields. Payload starts at byte 24.
    let mut bytes = Vec::with_capacity(24 + value.len());
    bytes.extend_from_slice(&u64::from(address).to_le_bytes());
    bytes.extend_from_slice(&(count as u32).to_le_bytes());
    bytes.extend_from_slice(&[0; 12]);
    bytes.extend_from_slice(value);
    bytes
}

struct Process(Child);

impl Drop for Process {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

pub struct Keil {
    process: Process,
    stream: TcpStream,
    input: u32,
    output: u32,
    serial: u32,
    pub pid: u32,
    pub version: u32,
}

impl Keil {
    pub fn launch(uv4: &Path, project: &Path) -> Result<Self> {
        ensure!(uv4.is_file(), "请指定 Keil 安装目录中的 UV4.exe");
        ensure!(
            project
                .file_name()
                .is_some_and(|name| name == "clock_sim.uvprojx")
                && project.is_file(),
            "请选择整合包内的 clock_sim.uvprojx"
        );
        ensure!(
            project
                .with_file_name("clock_sim")
                .join("clock_sim.axf")
                .is_file(),
            "Keil 交互用 AXF 缺失，请先构建 ClockLink_Interactive 目标"
        );
        let port = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?
            .local_addr()?
            .port();
        let mut process = Process(
            Command::new(uv4)
                .current_dir(project.parent().context("Keil 工程目录无效")?)
                .arg("-d")
                .arg(project.file_name().unwrap())
                .arg("-s")
                .arg(port.to_string())
                .spawn()
                .context("启动 Keil µVision")?,
        );
        let pid = process.0.id();
        let until = Instant::now() + Duration::from_secs(35);
        let mut problem = None;
        loop {
            if process.0.try_wait()?.is_some() {
                bail!("Keil 在进入交互仿真前退出");
            }
            if let Ok(mut stream) = TcpStream::connect((Ipv4Addr::LOCALHOST, port)) {
                stream.set_read_timeout(Some(Duration::from_secs(6)))?;
                stream.set_write_timeout(Some(Duration::from_secs(2)))?;
                stream.set_nodelay(true)?;
                let setup = (|| -> Result<(u32, u32, u32)> {
                    let version =
                        request(&mut stream, VERSION, &[]).context("Keil UVSOCK 版本握手")?;
                    ensure!(version.len() >= 4, "无法确认 Keil UVSOCK 版本");
                    // UVSOCK starts listening before the AXF and the debugger INI are loaded.
                    // Keil 5.x can drop a debugger request during that startup interval.
                    thread::sleep(Duration::from_secs(5));
                    let status =
                        request(&mut stream, DEBUG_STATUS, &[]).context("读取 Keil 调试状态")?;
                    ensure!(
                        status.len() >= 4 && word(&status, 0) == 1,
                        "Keil 尚未运行，请确认工程使用 Use Simulator"
                    );
                    Ok((
                        word(&version, 0),
                        address(&mut stream, "KeilClock_Input")?,
                        address(&mut stream, "KeilClock_Output")?,
                    ))
                })();
                match setup {
                    Ok((version, input, output)) => {
                        stream.set_read_timeout(Some(Duration::from_secs(2)))?;
                        let mut sim = Self {
                            process,
                            stream,
                            input,
                            output,
                            serial: 0,
                            pid,
                            version,
                        };
                        sim.wait_memory(0, OUTPUT_SIZE)?;
                        return Ok(sim);
                    }
                    Err(error) => problem = Some(error),
                }
            }
            if Instant::now() >= until {
                bail!(
                    "Keil 交互仿真启动超时。{}",
                    problem.map_or_else(|| "未连接到本机 UVSOCK".into(), |e| format!("{e:#}"))
                );
            }
            thread::sleep(Duration::from_millis(220));
        }
    }

    pub fn alive(&mut self) -> bool {
        self.process
            .0
            .try_wait()
            .is_ok_and(|status| status.is_none())
    }

    pub fn show_window(&mut self, visible: bool) -> Result<()> {
        request(
            &mut self.stream,
            if visible { SHOW_WINDOW } else { HIDE_WINDOW },
            &[],
        )?;
        Ok(())
    }

    fn wait_memory(&mut self, serial: u32, size: usize) -> Result<Vec<u8>> {
        let until = Instant::now() + Duration::from_secs(4);
        loop {
            let mut response = request(
                &mut self.stream,
                READ_MEMORY,
                &memory(self.output, size, &[]),
            )?;
            ensure!(
                response.len() >= size + 24 && word(&response, 8) as usize == size,
                "Keil OLED 数据长度错误"
            );
            let data = &response[24..];
            ensure!(
                word(data, 0) == 0 || word(data, 0) == MAGIC,
                "请选择与本版上位机配套的 Keil 仿真工程和 AXF"
            );
            if word(data, 0) == MAGIC
                && word(data, 4) == serial
                && word(data, OUTPUT_SIZE - 4) == serial
            {
                return Ok(response.split_off(24));
            }
            ensure!(
                Instant::now() < until && self.alive(),
                "Keil 未提交新帧。若在调试器中暂停了运行，请按 F5 后重新连接"
            );
            thread::sleep(Duration::from_millis(2));
        }
    }

    fn advance(
        &mut self,
        ms: u32,
        buttons: u32,
        command: u32,
        argument: u32,
        size: usize,
    ) -> Result<Vec<u8>> {
        ensure!(ms <= 10_000 && buttons < 64, "仿真步长或按键位图超出范围");
        self.serial = self.serial.wrapping_add(1);
        let payload: Vec<u8> = [self.serial, ms, buttons, command, argument]
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect();
        request(
            &mut self.stream,
            WRITE_MEMORY,
            &memory(self.input, payload.len(), &payload),
        )?;
        self.wait_memory(self.serial, size)
    }

    pub fn step(&mut self, ms: u32, buttons: u32, command: u32, argument: u32) -> Result<Snapshot> {
        Snapshot::decode(&self.advance(ms, buttons, command, argument, OUTPUT_SIZE)?)
    }

    pub fn step_video(
        &mut self,
        ms: u32,
        buttons: u32,
        command: u32,
        argument: u32,
        after_frame: u32,
    ) -> Result<(Snapshot, Vec<VideoFrame>)> {
        let memory = self.advance(ms, buttons, command, argument, VIDEO_OUTPUT_SIZE)?;
        let snapshot = Snapshot::decode(&memory)?;
        let count = snapshot.frames.wrapping_sub(after_frame);
        ensure!(count <= VIDEO_CAPACITY, "Keil OLED 帧历史已被覆盖");
        let mut video = Vec::with_capacity(count as usize);
        for i in 1..=count {
            let number = after_frame.wrapping_add(i);
            let index = OUTPUT_SIZE + (number % VIDEO_CAPACITY) as usize * VIDEO_FRAME_SIZE;
            let frame = &memory[index..index + VIDEO_FRAME_SIZE];
            ensure!(word(frame, 0) == number, "Keil OLED 帧历史序号不连续");
            video.push(VideoFrame {
                tick_ms: word(frame, 4),
                pixels: frame[8..].try_into()?,
            });
        }
        Ok((snapshot, video))
    }
}
