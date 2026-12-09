use crate::board::Board;
use anyhow::{bail, ensure, Context, Result};
use serialport::SerialPortType;
use std::fmt::Write;
use std::fs::File;
use std::io::Read;
use std::path::Path;
use std::thread::sleep;
use std::time::{Duration, Instant};

const HEADER: usize = 24;
const APP_BASE: u32 = 0x0800_2000;
const APP_LIMIT: usize = 56 * 1024;
const BOARD_ID: u32 = 0x103c8;
const CHUNK: usize = 64;
const ASSET_BASE: u32 = 0x002000;
const FONT_BANK_BASE: u32 = 0x152000;
const FONT_MAGIC: &[u8; 8] = b"CLKLFNT2";
const FONT_BANK: &[u8; 4888] = include_bytes!("../assets/clocklink-font-bank.bin");

pub struct Image {
    bytes: Vec<u8>,
    pub crc: u32,
}

pub(crate) fn crc32(bytes: &[u8]) -> u32 {
    let mut crc = u32::MAX;
    for &byte in bytes {
        crc ^= u32::from(byte);
        for _ in 0..8 {
            crc = (crc >> 1) ^ (0xedb88320 & 0u32.wrapping_sub(crc & 1));
        }
    }
    !crc
}

impl Image {
    pub fn load(path: &Path) -> Result<Self> {
        let mut file = Vec::new();
        File::open(path)
            .context("无法读取固件包。")?
            .take((HEADER + APP_LIMIT + 1) as u64)
            .read_to_end(&mut file)?;
        Self::decode(file)
    }

    fn decode(mut file: Vec<u8>) -> Result<Self> {
        ensure!(
            (HEADER + 8..=HEADER + APP_LIMIT).contains(&file.len())
                && &file[..8] == b"CLKFW1\0\0",
            "请选择 ClockLink 的 .clkfw 固件包。"
        );
        let word = |offset| u32::from_le_bytes(file[offset..offset + 4].try_into().unwrap());
        let length = word(16) as usize;
        let sum = word(20);
        ensure!(
            word(8) == BOARD_ID && word(12) == APP_BASE && length == file.len() - HEADER,
            "固件包型号、应用地址或长度有误。"
        );
        let (sp, entry) = (word(HEADER), word(HEADER + 4));
        ensure!(
            (0x2000_0001..=0x2000_5000).contains(&sp) && sp % 8 == 0
                && entry & 1 == 1 && (APP_BASE..APP_BASE + length as u32).contains(&(entry & !1)),
            "固件入口向量无效。"
        );
        let bytes = file.split_off(HEADER);
        ensure!(crc32(&bytes) == sum, "固件包 CRC32 校验失败。");
        Ok(Self { bytes, crc: sum })
    }
}

pub fn transfer(board: &mut Board, image: &Image, mut progress: impl FnMut(usize, usize)) -> Result<()> {
    ensure!(
        !board.snapshot.simulated && board.snapshot.supports("IAP")
            && board.snapshot.info.get("MCU").is_some_and(|value| value == "STM32F103C8"),
        "此设备需要先通过板载 SWD 安装 ClockLink Bootloader。"
    );
    if image.bytes.windows(FONT_MAGIC.len()).any(|marker| marker == FONT_MAGIC) {
        prepare_font_bank(board).context("写入配套数字字体失败。")?;
    }
    let total = image.bytes.len();
    let timeout = Duration::from_millis(1800);
    let begin = format!("FW B {total:08X} {:08X}", image.crc);
    ensure!(board.firmware_request(&begin, "OK,FW,B", timeout)? == "OK,FW,B",
            "板卡当前不能开始升级。");
    progress(0, total);
    for (index, part) in image.bytes.chunks(CHUNK).enumerate() {
        let offset = index * CHUNK;
        let mut request = format!("FW W {offset:06X} ");
        for byte in part {
            write!(request, "{byte:02X}").unwrap();
        }
        let acknowledgement = format!("OK,FW,W,{offset:06X}");
        let mut accepted = false;
        for _ in 0..4 {
            if board.firmware_request(&request, &acknowledgement, timeout)
                .is_ok_and(|reply| reply == acknowledgement) {
                accepted = true;
                break;
            }
            sleep(Duration::from_millis(75));
        }
        ensure!(accepted, "板卡未确认写入偏移 {offset:06X}，可重新发送固件包。");
        if index % 8 == 0 || offset + part.len() == total {
            progress(offset + part.len(), total);
        }
    }
    // A device may reset before the final USB packet makes it back to the host.
    for _ in 0..3 {
        match board.firmware_request("FW C", "OK,FW,C", Duration::from_secs(6)) {
            Ok(reply) if reply == "OK,FW,C" => return Ok(()),
            Err(_) => return Ok(()),
            _ => sleep(Duration::from_millis(100)),
        }
    }
    bail!("板卡拒绝提交升级。旧应用仍可正常使用。")
}

fn prepare_font_bank(board: &mut Board) -> Result<()> {
    let header = board.read_flash_region("EXT", ASSET_BASE, 12)?;
    if &header[..4] == b"CLAF" && header[4..6] == [1, 0] && (1..=15).contains(&header[6]) {
        let total = u32::from_le_bytes(header[8..12].try_into()?);
        for index in 0..u32::from(header[6]) {
            let entry = board.read_flash_region("EXT", ASSET_BASE + 12 + 16 * index, 16)?;
            let offset = u32::from_le_bytes(entry[4..8].try_into()?);
            let length = u32::from_le_bytes(entry[8..12].try_into()?);
            if &entry[..4] == b"FNT3" && length == 4880 && offset >= 256
                && offset.checked_add(length).is_some_and(|end| end <= total)
                && total <= 0x154000 - ASSET_BASE
            {
                let expected = u32::from_le_bytes(entry[12..16].try_into()?);
                let fonts = read_assets(board, ASSET_BASE + offset, length as usize)?;
                if crc32(&fonts) == expected {
                    return Ok(());
                }
            }
        }
        ensure!(total <= FONT_BANK_BASE - ASSET_BASE, "现有资源覆盖了备用字体区。");
    }
    let existing = read_assets(board, FONT_BANK_BASE, FONT_BANK.len())?;
    if existing == FONT_BANK {
        return Ok(());
    }
    ensure!(existing.iter().zip(FONT_BANK).all(|(old, new)| old & new == *new),
            "备用字体区已有其他数据。");

    // Program and verify complete records before publishing the bank marker.
    let first = FONT_MAGIC.len();
    for (index, chunk) in FONT_BANK[first..].chunks(CHUNK).enumerate() {
        let offset = first + index * CHUNK;
        if existing[offset..offset + chunk.len()] != *chunk {
            board.write_flash("EXT", FONT_BANK_BASE + offset as u32, chunk)?;
        }
    }
    ensure!(read_assets(board, FONT_BANK_BASE + first as u32, FONT_BANK.len() - first)? == FONT_BANK[first..],
            "备用字体回读不一致。");
    board.write_flash("EXT", FONT_BANK_BASE, FONT_MAGIC)?;
    ensure!(board.read_flash_region("EXT", FONT_BANK_BASE, first)? == FONT_MAGIC, "备用字体提交失败。");
    Ok(())
}

fn read_assets(board: &mut Board, base: u32, length: usize) -> Result<Vec<u8>> {
    let mut bytes = Vec::with_capacity(length);
    for offset in (0..length).step_by(CHUNK) {
        bytes.extend(board.read_flash_region("EXT", base + offset as u32, CHUNK.min(length - offset))?);
    }
    Ok(bytes)
}

pub struct Device {
    port: String,
    serial: Option<String>,
}

impl Device {
    pub fn current(port: &str) -> Self {
        let serial = serialport::available_ports().unwrap_or_default().into_iter().find_map(|item| {
            match item.port_type {
                SerialPortType::UsbPort(info) if item.port_name == port => info.serial_number,
                _ => None,
            }
        });
        Self { port: port.to_owned(), serial }
    }

    fn port(&self) -> Option<String> {
        let ports = serialport::available_ports().ok()?;
        if let Some(serial) = &self.serial {
            return ports.into_iter().find_map(|item| match item.port_type {
                SerialPortType::UsbPort(info) if info.vid == 0x1a86 && info.pid == 0x7021
                    && info.serial_number.as_ref() == Some(serial) => Some(item.port_name),
                _ => None,
            });
        }
        ports.iter().any(|item| item.port_name == self.port).then(|| self.port.clone())
    }

    pub fn wait(self, expected_crc: u32, mut waiting_for_usb: impl FnMut()) -> Result<Board> {
        let began = Instant::now();
        let mut advised = false;
        sleep(Duration::from_secs(2));
        while began.elapsed() < Duration::from_secs(75) {
            if let Some(port) = self.port()
                && let Ok(mut board) = Board::connect(&port, false)
                && let Ok(status) = board.firmware_request("FW S", "OK,FW,S,", Duration::from_millis(850))
                && let Some((state, crc)) = status.strip_prefix("OK,FW,S,").and_then(|s| s.split_once(','))
                && u32::from_str_radix(crc, 16).ok() == Some(expected_crc)
            {
                match state {
                    "4" => return Ok(board),
                    "6" => bail!("新版启动未确认，板卡已恢复旧固件。"),
                    "7" => bail!("板卡拒绝安装，旧固件仍可正常使用。"),
                    _ => {}
                }
            }
            if !advised && began.elapsed() >= Duration::from_secs(25) {
                waiting_for_usb();
                advised = true;
            }
            sleep(Duration::from_millis(420));
        }
        bail!("尚未收到升级确认。请检查 Type‑C 连接，再连接设备查看当前固件版本。")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_only_valid_relocated_packages() {
        assert_eq!(crc32(b"123456789"), 0xcbf43926);
        let mut bytes = 0x20005000u32.to_le_bytes().to_vec();
        bytes.extend((APP_BASE + 9).to_le_bytes());
        bytes.extend([0, 0]);
        let mut file = b"CLKFW1\0\0".to_vec();
        for field in [BOARD_ID, APP_BASE, bytes.len() as u32, crc32(&bytes)] {
            file.extend(field.to_le_bytes());
        }
        file.extend(&bytes);
        assert_eq!(Image::decode(file.clone()).unwrap().bytes, bytes);
        file[HEADER + 8] ^= 1;
        assert!(Image::decode(file).is_err());
    }
}
