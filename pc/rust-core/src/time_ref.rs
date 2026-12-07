use crate::{board::Board, courses};
use anyhow::{Context, Result, bail, ensure};
use chrono::{DateTime, Datelike, NaiveDateTime, TimeDelta, Timelike, Utc};
use serde::Serialize;
use std::net::{ToSocketAddrs, UdpSocket};
use std::time::{Duration, Instant};

pub const REFRESH: Duration = Duration::from_secs(15 * 60);
pub const RETRY: Duration = Duration::from_secs(30);
const FRESH_FOR: Duration = Duration::from_secs(30 * 60);
const REPLY_TIMEOUT: Duration = Duration::from_millis(1300);
const NTP_EPOCH_OFFSET: i64 = 2_208_988_800;
const ERA_SECONDS: i64 = 1 << 32;
const RTC_TOLERANCE_MS: i64 = 1500;

#[derive(Clone, Copy, Serialize)]
pub struct Source {
    pub name: &'static str,
    pub server: &'static str,
}

const SOURCES: [Source; 2] = [
    Source {
        name: "香港天文台",
        server: "stdtime.gov.hk",
    },
    Source {
        name: "美国国家标准与技术研究院（NIST）",
        server: "time.nist.gov",
    },
];

pub struct Reference {
    pub source: Source,
    pub rtt: Duration,
    measured_at: Instant,
    utc_at_measurement: DateTime<Utc>,
}

impl Reference {
    pub fn fresh(&self) -> bool {
        self.measured_at.elapsed() < FRESH_FOR
    }

    pub fn now(&self) -> NaiveDateTime {
        courses::beijing(
            self.utc_at_measurement
                + TimeDelta::from_std(self.measured_at.elapsed()).unwrap_or_default(),
        )
    }

    pub fn fetch() -> Result<Self> {
        let mut errors = Vec::new();
        for source in SOURCES {
            match query(source) {
                Ok(reference) => return Ok(reference),
                Err(error) => errors.push(format!("{}：{error}", source.server)),
            }
        }
        bail!("官方时源暂不可用（{}）", errors.join("，"))
    }

    pub fn check_board(&self, board: &mut Board) -> Result<Check> {
        ensure!(self.fresh(), "时源读数已过期。");
        let delta_ms = |board: &Board| -> Option<i64> {
            let rtc = board.snapshot.clock().ok()?;
            // The RTC reports whole seconds, which cover a 1 s interval.
            let difference = (rtc + TimeDelta::milliseconds(500) - self.now()).num_milliseconds();
            Some(difference)
        };
        let matches = |board: &Board| {
            board.snapshot.rtc_ok
                && !board.snapshot.manual
                && delta_ms(board).is_some_and(|delta| delta.abs() <= RTC_TOLERANCE_MS)
        };
        board.sample()?;
        let before = delta_ms(board);
        ensure!(board.snapshot.ring == 0, "等板卡响铃结束后继续校时。");
        if matches(board) {
            return Ok(Check::from_board(board, self.now(), before, false));
        }

        // Start the hardware's whole second shortly before the next official boundary.
        // The command is queued by the firmware and applied by its RTC task.
        let position = self.now().nanosecond() / 1_000_000;
        let wait = (1900 - position) % 1000;
        if wait > 0 {
            std::thread::sleep(Duration::from_millis(u64::from(wait)));
        }
        let target = self.now() + TimeDelta::milliseconds(200);
        courses::minute_key(target)?;
        board.request(
            &format!("SETTIME {}", target.format("%Y-%m-%d %H:%M:%S")),
            "OK,TIME_QUEUED",
        )?;
        for _ in 0..6 {
            std::thread::sleep(Duration::from_millis(180));
            board.sample()?;
            if board.snapshot.rtc_ok
                && delta_ms(board).is_some_and(|delta| delta.abs() <= RTC_TOLERANCE_MS)
            {
                board.settings()?;
                if matches(board) {
                    return Ok(Check::from_board(board, self.now(), before, true));
                }
            }
        }
        bail!("板卡已收到校时命令，RTC 回读仍未对齐。")
    }
}

#[derive(Serialize)]
pub struct Check {
    pub verified_at: String,
    pub rtc: String,
    pub previous_offset_ms: Option<i64>,
    pub adjusted: bool,
}

impl Check {
    fn from_board(
        board: &Board,
        when: NaiveDateTime,
        previous_offset_ms: Option<i64>,
        adjusted: bool,
    ) -> Self {
        Self {
            verified_at: when.format("%Y-%m-%d %H:%M:%S").to_string(),
            rtc: format!("{} {}", board.snapshot.date, board.snapshot.time),
            previous_offset_ms,
            adjusted,
        }
    }
}

fn query(source: Source) -> Result<Reference> {
    let peers: Vec<_> = (source.server, 123_u16)
        .to_socket_addrs()?
        .take(3)
        .collect();
    let mut error = anyhow::anyhow!("时源域名无可用地址。");
    for peer in peers {
        match exchange(peer, source) {
            Ok(sample) => return Ok(sample),
            Err(failure) => error = failure,
        }
    }
    Err(error)
}

fn exchange(peer: std::net::SocketAddr, source: Source) -> Result<Reference> {
    let socket = UdpSocket::bind(if peer.is_ipv4() {
        "0.0.0.0:0"
    } else {
        "[::]:0"
    })?;
    socket.set_write_timeout(Some(REPLY_TIMEOUT))?;
    socket.set_read_timeout(Some(REPLY_TIMEOUT))?;
    socket.connect(peer)?;
    let mut packet = [0u8; 48];
    packet[0] = 0x23; // NTP v4, client mode.
    let utc = Utc::now();
    let seconds = (utc.timestamp() + NTP_EPOCH_OFFSET) as u32;
    let fraction = ((u64::from(utc.timestamp_subsec_nanos()) << 32) / 1_000_000_000) as u32;
    packet[40..44].copy_from_slice(&seconds.to_be_bytes());
    packet[44..48].copy_from_slice(&fraction.to_be_bytes());
    let sent = Instant::now();
    socket.send(&packet)?;
    let mut response = [0u8; 512];
    let size = socket.recv(&mut response).context("未收到 NTP 回包")?;
    let received = Instant::now();
    let rtt = received.duration_since(sent);
    let utc_at_measurement = interpret(&response[..size], &packet[40..48], rtt)?;
    Ok(Reference {
        source,
        rtt,
        measured_at: received,
        utc_at_measurement,
    })
}

fn interpret(response: &[u8], originate: &[u8], rtt: Duration) -> Result<DateTime<Utc>> {
    ensure!(
        response.len() >= 48 && response[24..32] == *originate,
        "NTP 回包与请求不匹配。"
    );
    let (leap, version, mode) = (response[0] >> 6, (response[0] >> 3) & 7, response[0] & 7);
    ensure!(
        leap != 3 && (3..=4).contains(&version) && mode == 4 && (1..=15).contains(&response[1]),
        "NTP 服务器未提供同步时间。"
    );
    let received_by_server = timestamp(&response[32..40])?;
    let transmitted = timestamp(&response[40..48])?;
    let server_processing = (transmitted - received_by_server)
        .to_std()
        .context("NTP 处理时间异常。")?;
    ensure!(
        rtt <= REPLY_TIMEOUT && server_processing <= rtt + Duration::from_millis(15),
        "NTP 往返延迟异常。"
    );
    let transit = rtt.saturating_sub(server_processing) / 2;
    Ok(transmitted + TimeDelta::from_std(transit)?)
}

fn timestamp(bytes: &[u8]) -> Result<DateTime<Utc>> {
    let seconds = i64::from(u32::from_be_bytes(bytes[..4].try_into()?));
    let fraction = u64::from(u32::from_be_bytes(bytes[4..].try_into()?));
    ensure!(seconds != 0 || fraction != 0, "NTP 时间戳无效。");
    // The supported 2000–2099 interval crosses the 2036 NTP era boundary.
    let era = if seconds < NTP_EPOCH_OFFSET {
        ERA_SECONDS
    } else {
        0
    };
    let date = DateTime::from_timestamp(
        seconds + era - NTP_EPOCH_OFFSET,
        ((fraction * 1_000_000_000) >> 32) as u32,
    )
    .context("NTP 时间戳超出范围。")?;
    ensure!(
        (2000..=2099).contains(&date.year()),
        "NTP 时间戳超出板卡支持范围。"
    );
    Ok(date)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn corrects_transit_and_rejects_unsynchronized_or_unmatched_reply() -> Result<()> {
        let stamp = |date: i64| ((date + NTP_EPOCH_OFFSET) as u32).to_be_bytes();
        let origin = [1; 8];
        let mut packet = [0u8; 48];
        packet[0] = 0x24;
        packet[1] = 2;
        packet[24..32].copy_from_slice(&origin);
        let epoch = 1_800_000_000;
        packet[32..36].copy_from_slice(&stamp(epoch));
        packet[40..44].copy_from_slice(&stamp(epoch));
        let value = interpret(&packet, &origin, Duration::from_millis(100))?;
        assert_eq!(value.timestamp_millis(), epoch * 1000 + 50);
        assert!(interpret(&packet, &[0; 8], Duration::from_millis(100)).is_err());
        packet[0] |= 0xc0;
        assert!(interpret(&packet, &origin, Duration::from_millis(100)).is_err());
        Ok(())
    }
}
