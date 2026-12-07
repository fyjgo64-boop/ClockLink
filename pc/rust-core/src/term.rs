//! The host prepares a complete semester. The STM32 can seek a date without
//! decoding JSON or rendering Chinese glyphs, and the UTF-8 book is retained.

use crate::courses::{Book, minute_key};
use anyhow::{Context, Result, ensure};
use chrono::NaiveDate;
use miniz_oxide::deflate::compress_to_vec_zlib;
use serde::Deserialize;
use std::collections::BTreeMap;

pub const SLOT_BYTES: u32 = 0x40000;
pub const FRAME_BYTES: usize = 1024;
pub const PAGES_PER_DAY: usize = 15;
const HEADER_BYTES: usize = 12;
const META_BYTES: usize = 12;
const ARCHIVE_JSON: u16 = 0;
const ARCHIVE_ZLIB: u16 = 1;

#[derive(Deserialize)]
pub struct DayFrames {
    date: String,
    frames: String,
}

pub struct Term {
    pub keys: usize,
    pub days: usize,
    pub frames: usize,
    pub body: Vec<u8>,
}

fn day_key(date: &str) -> Result<u16> {
    let date = NaiveDate::parse_from_str(date, "%Y-%m-%d").context("课表日期无效。")?;
    Ok((minute_key(date.and_hms_opt(0, 0, 0).unwrap())? >> 11) as u16)
}

pub fn decode_frames(hex: &str, count: usize) -> Result<Vec<u8>> {
    ensure!(
        hex.len() == 2 * FRAME_BYTES * count && hex.bytes().all(|byte| byte.is_ascii_hexdigit()),
        "课表 OLED 画面数据不完整。"
    );
    (0..hex.len())
        .step_by(2)
        .map(|offset| Ok(u8::from_str_radix(&hex[offset..offset + 2], 16)?))
        .collect()
}

pub fn encode(book: &Book, empty: &str, days: Vec<DayFrames>, per_page: usize) -> Result<Term> {
    let keys = book.term_keys(book.lead)?;
    let mut pages_needed = BTreeMap::<u16, usize>::new();
    for lesson in &book.lessons {
        let (date, _) = lesson.start.split_once('T').context("课表日期无效。")?;
        *pages_needed.entry(day_key(date)?).or_default() += 1;
    }
    ensure!(
        days.len() == pages_needed.len(),
        "整学期的课表画面缺少日期。"
    );
    let first = *pages_needed
        .first_key_value()
        .context("课表里没有课程。")?
        .0;
    let end = *pages_needed.last_key_value().context("课表里没有课程。")?.0;
    let span = usize::from(end - first) + 1;
    let frames: usize = 1 + pages_needed
        .values()
        .map(|count| count.div_ceil(per_page))
        .sum::<usize>();
    let fixed_bytes = META_BYTES + 4 * keys.len() + 2 * span + frames * FRAME_BYTES;
    let raw_book = serde_json::to_vec(book)?;
    // The STM32 seeks within the index and bitmaps. The host archive at the tail can be compressed.
    let (archive_format, book_bytes) =
        if fixed_bytes + HEADER_BYTES + raw_book.len() <= SLOT_BYTES as usize {
            (ARCHIVE_JSON, raw_book)
        } else {
            (ARCHIVE_ZLIB, compress_to_vec_zlib(&raw_book, 6))
        };
    let payload_bytes = fixed_bytes + book_bytes.len();
    ensure!(
        payload_bytes + HEADER_BYTES <= SLOT_BYTES as usize,
        "整学期课表需要 {} KiB，板卡每份最多保存 {} KiB。",
        (payload_bytes + HEADER_BYTES).div_ceil(1024),
        SLOT_BYTES / 1024
    );
    let mut index = vec![0_u16; span];
    let mut bitmaps = decode_frames(empty, 1)?;
    for ((expected_day, lessons), supplied) in pages_needed.iter().zip(days) {
        let count = lessons.div_ceil(per_page);
        ensure!(
            count <= PAGES_PER_DAY,
            "{} 当天需要 {} 页，超过板卡每日 {} 页的容量。",
            supplied.date,
            count,
            PAGES_PER_DAY
        );
        ensure!(
            day_key(&supplied.date)? == *expected_day,
            "整学期课表日期与课程数据不一致。"
        );
        let page = bitmaps.len() / FRAME_BYTES;
        index[usize::from(expected_day - first)] = ((page as u16) << 4) | count as u16;
        bitmaps.extend(decode_frames(&supplied.frames, count)?);
    }
    for byte in &mut bitmaps {
        *byte = !*byte;
    }

    // SlotHeader is emitted by Board. Follow it with the layout below.
    let mut body = Vec::with_capacity(payload_bytes);
    for field in [first, span as u16, frames as u16, archive_format] {
        body.extend(field.to_le_bytes());
    }
    body.extend((book_bytes.len() as u32).to_le_bytes());
    for key in &keys {
        body.extend(key.to_le_bytes());
    }
    for entry in index {
        body.extend(entry.to_le_bytes());
    }
    body.extend(bitmaps);
    body.extend(book_bytes);
    Ok(Term {
        keys: keys.len(),
        days: pages_needed.len(),
        frames,
        body,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::courses::Lesson;
    use chrono::{Days, NaiveDateTime};
    use miniz_oxide::inflate::decompress_to_vec_zlib_with_limit;

    #[test]
    fn new_year_index_and_reminders_cross_midnight() -> Result<()> {
        let days = ["2026-12-31", "2027-01-01"];
        let book = Book {
            source: Some("跨年课表".into()),
            lead: 10,
            lessons: days
                .iter()
                .map(|date| Lesson {
                    start: format!("{date}T00:05"),
                    title: "课程".into(),
                    room: "教室".into(),
                })
                .collect(),
        };
        let frame = "00".repeat(FRAME_BYTES);
        let payload = encode(
            &book,
            &frame,
            days.iter()
                .map(|date| DayFrames {
                    date: (*date).to_owned(),
                    frames: frame.clone(),
                })
                .collect(),
            1,
        )?;
        assert_eq!((payload.keys, payload.days, payload.frames), (2, 2, 3));
        let gap = usize::from(day_key(days[1])? - day_key(days[0])?);
        let index = META_BYTES + 8;
        assert_eq!(&payload.body[index..index + 2], &17_u16.to_le_bytes());
        assert!(
            payload.body[index + 2..index + 2 * gap]
                .iter()
                .all(|&b| b == 0)
        );
        assert_eq!(
            &payload.body[index + 2 * gap..index + 2 * gap + 2],
            &33_u16.to_le_bytes()
        );
        for (row, alarm) in ["2026-12-30T23:55", "2026-12-31T23:55"].iter().enumerate() {
            let key = minute_key(NaiveDateTime::parse_from_str(alarm, "%Y-%m-%dT%H:%M")?)?;
            let start = META_BYTES + 4 * row;
            assert_eq!(&payload.body[start..start + 4], &key.to_le_bytes());
        }
        let text = index + 2 * (gap + 1) + 3 * FRAME_BYTES;
        assert_eq!(
            serde_json::from_slice::<Book>(&payload.body[text..])?.lessons,
            book.lessons
        );
        Ok(())
    }

    #[test]
    fn fits_a_full_semester_with_one_class_per_page() -> Result<()> {
        let first = NaiveDate::from_ymd_opt(2026, 9, 7).unwrap();
        let mut book = Book {
            source: Some("示例班课表".into()),
            lead: 10,
            lessons: Vec::new(),
        };
        let frame = "00".repeat(FRAME_BYTES);
        let mut days = Vec::new();
        for day in 0..48 {
            let date = first.checked_add_days(Days::new(day)).unwrap().to_string();
            let count = if day == 47 { 4 } else { 5 };
            for hour in 8..8 + count {
                book.lessons.push(Lesson {
                    start: format!("{date}T{hour:02}:00"),
                    title: "用于检查一页一节课的示例课程".into(),
                    room: "第一教学楼 B305 多媒体教室".into(),
                });
            }
            days.push(DayFrames {
                date,
                frames: frame.repeat(count),
            });
        }
        let raw = serde_json::to_vec(&book)?;
        let payload = encode(&book, &frame, days, 1)?;
        assert_eq!((payload.keys, payload.days, payload.frames), (239, 48, 240));
        assert_eq!(&payload.body[6..8], &ARCHIVE_ZLIB.to_le_bytes());
        assert!(payload.body.len() + HEADER_BYTES <= SLOT_BYTES as usize);
        let span = u16::from_le_bytes(payload.body[2..4].try_into()?) as usize;
        let index = META_BYTES + payload.keys * 4;
        assert_eq!(&payload.body[index..index + 2], &(16_u16 | 5).to_le_bytes());
        let offset = index + 2 * span + payload.frames * FRAME_BYTES;
        let expanded = decompress_to_vec_zlib_with_limit(&payload.body[offset..], raw.len())
            .expect("valid compressed timetable");
        assert_eq!(expanded, raw);
        Ok(())
    }
}
