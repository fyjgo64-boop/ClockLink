//! The host prepares a complete semester. The STM32 can seek a date without
//! decoding JSON or rendering Chinese glyphs, and the UTF-8 book is retained.

use crate::courses::{Book, minute_key};
use anyhow::{Context, Result, ensure};
use chrono::NaiveDate;
use miniz_oxide::deflate::compress_to_vec_zlib;
use serde::Deserialize;
use std::collections::{BTreeMap, HashMap};

pub const SLOT_BYTES: u32 = 0x40000;
pub const FRAME_BYTES: usize = 1024;
pub const PAGES_PER_DAY: usize = 15;
pub const RAW_MAGIC: &[u8; 4] = b"TRM1";
pub const PACKED_MAGIC: &[u8; 4] = b"TRM2";
pub const COURSE_META: &[u8; 4] = b"CLN1";
const HEADER_BYTES: usize = 12;
const META_BYTES: usize = 12;
const ARCHIVE_JSON: u16 = 0;
const ARCHIVE_ZLIB: u16 = 1;
const PAGE_HEADER_BYTES: usize = 256;

#[derive(Deserialize)]
pub struct DayFrames {
    date: String,
    frames: String,
}

pub struct Term {
    pub magic: &'static [u8; 4],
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

pub fn fingerprint(book: &Book, lead: u16) -> Result<u32> {
    let mut lessons: Vec<_> = book.lessons.iter().collect();
    lessons.sort_unstable();
    Ok(crate::firmware::crc32(&serde_json::to_vec(&(lead, lessons))?))
}

pub fn encode(book: &Book, empty: &str, days: Vec<DayFrames>, per_page: usize, packed: bool, metadata: bool) -> Result<Term> {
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
    ensure!(frames <= 4096, "课表总页数超出日期索引范围。");
    let fixed_bytes = META_BYTES + 4 * keys.len() + 2 * span;
    let raw_book = serde_json::to_vec(book)?;
    // The STM32 seeks within the index and bitmaps. The host archive at the tail can be compressed.
    let (archive_format, book_bytes) =
        if !packed && fixed_bytes + frames * FRAME_BYTES + HEADER_BYTES + raw_book.len() <= SLOT_BYTES as usize {
            (ARCHIVE_JSON, raw_book)
        } else {
            let compressed = compress_to_vec_zlib(&raw_book, 6);
            if packed && raw_book.len() <= compressed.len() {
                (ARCHIVE_JSON, raw_book)
            } else {
                (ARCHIVE_ZLIB, compressed)
            }
        };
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
    let mut magic = RAW_MAGIC;
    if packed {
        let flat = pack_bitmaps(&bitmaps, false);
        let shared = pack_bitmaps(&bitmaps, true);
        let compressed = if shared.len() < flat.len() { shared } else { flat };
        if compressed.len() < bitmaps.len() {
            magic = PACKED_MAGIC;
            bitmaps = compressed;
        }
    }
    let extra_bytes = if metadata { 8 + 2 * frames } else { 0 };
    let payload_bytes = fixed_bytes + bitmaps.len() + book_bytes.len() + extra_bytes;
    ensure!(
        payload_bytes + HEADER_BYTES <= SLOT_BYTES as usize,
        "整学期课表需要 {} KiB，板卡每份最多保存 {} KiB。",
        (payload_bytes + HEADER_BYTES).div_ceil(1024),
        SLOT_BYTES / 1024
    );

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
    if metadata {
        body.extend(COURSE_META);
        body.extend(fingerprint(book, book.lead)?.to_le_bytes());
        body.extend(u16::MAX.to_le_bytes()); // shared no-course frame
        if per_page == 1 {
            let mut lessons: Vec<_> = book.lessons.iter().collect();
            lessons.sort_unstable();
            for lesson in lessons {
                let time = chrono::NaiveDateTime::parse_from_str(&lesson.start, "%Y-%m-%dT%H:%M")?;
                let minute = (minute_key(time)? & 0x7ff) as u16;
                body.extend(minute.to_le_bytes());
            }
        } else {
            body.resize(payload_bytes, 0xff);
        }
    }
    Ok(Term {
        magic,
        keys: keys.len(),
        days: pages_needed.len(),
        frames,
        body,
    })
}

#[derive(Default)]
struct BitmapParts<'a> {
    ids: HashMap<&'a [u8], u16>,
    blocks: Vec<&'a [u8]>,
}

impl<'a> BitmapParts<'a> {
    fn id(&mut self, block: &'a [u8]) -> u16 {
        *self.ids.entry(block).or_insert_with(|| {
            let index = self.blocks.len() as u16;
            self.blocks.push(block);
            index
        })
    }
}

// TRM2 bitmap area: two counts and the blob length, optional (header, body)
// indices, one u32 offset per block plus an end sentinel, then the blocks.
// A block whose stored length equals its output length uses raw bytes.
fn pack_bitmaps(bitmaps: &[u8], shared: bool) -> Vec<u8> {
    let mut headers = BitmapParts::default();
    let mut bodies = BitmapParts::default();
    let mut page_index = Vec::new();
    for frame in bitmaps.chunks_exact(FRAME_BYTES) {
        if shared {
            let (head, body) = frame.split_at(PAGE_HEADER_BYTES);
            page_index.extend(headers.id(head).to_le_bytes());
            page_index.extend(bodies.id(body).to_le_bytes());
        } else {
            bodies.blocks.push(frame);
        }
    }
    let mut offsets = Vec::new();
    let mut blocks = Vec::new();
    for raw in headers.blocks.iter().chain(&bodies.blocks) {
        offsets.extend((blocks.len() as u32).to_le_bytes());
        let compressed = pack_bits(raw);
        blocks.extend_from_slice(if compressed.len() < raw.len() { &compressed } else { raw });
    }
    offsets.extend((blocks.len() as u32).to_le_bytes());
    let mut result = Vec::new();
    result.extend((headers.blocks.len() as u16).to_le_bytes());
    result.extend((bodies.blocks.len() as u16).to_le_bytes());
    result.extend((blocks.len() as u32).to_le_bytes());
    result.extend(page_index);
    result.extend(offsets);
    result.extend(blocks);
    result
}

fn pack_bits(data: &[u8]) -> Vec<u8> {
    let mut packed = Vec::new();
    let repeat = |offset: usize| {
        let byte = data[offset];
        data[offset..].iter().take(128).take_while(|&&value| value == byte).count()
    };
    let mut offset = 0;
    while offset < data.len() {
        let count = repeat(offset);
        if count >= 3 {
            packed.extend([((257 - count) as u8), data[offset]]);
            offset += count;
        } else {
            let start = offset;
            let end = data.len().min(start + 128);
            while offset < end && repeat(offset) < 3 {
                offset += 1;
            }
            packed.push((offset - start - 1) as u8);
            packed.extend(&data[start..offset]);
        }
    }
    packed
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
            false,
            false,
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
        let payload = encode(&book, &frame, days, 1, false, false)?;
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

    #[test]
    fn packed_bitmaps_keep_independent_lossless_frames() -> Result<()> {
        let mut first = vec![0xff; FRAME_BYTES];
        first[4..9].copy_from_slice(b"date1");
        first[300..307].copy_from_slice(b"letters");
        let mut second = first.clone();
        second[8] = b'2';
        let mut third: Vec<_> = (0..1024u32).map(|i| i.wrapping_mul(131) as u8).collect();
        third[0] = b'3';
        let bitmaps = [first, second, third].concat();
        for shared in [false, true] {
            let packed = pack_bitmaps(&bitmaps, shared);
            let heads = u16::from_le_bytes(packed[0..2].try_into()?) as usize;
            let bodies = u16::from_le_bytes(packed[2..4].try_into()?) as usize;
            let offsets = if shared { 20 } else { 8 };
            let data = offsets + 4 * (heads + bodies + 1);
            assert_eq!(if shared { bodies } else { heads }, if shared { 2 } else { 0 });
            for (index, reference) in bitmaps.chunks_exact(FRAME_BYTES).enumerate() {
                let offset = |block| -> usize {
                    let position = offsets + 4 * block;
                    u32::from_le_bytes(packed[position..position+4].try_into().unwrap()) as usize
                };
                let read = |block: usize, length: usize| -> Vec<u8> {
                    let block = &packed[data + offset(block)..data + offset(block+1)];
                    if block.len() == length {
                        return block.to_vec();
                    }
                    let mut out = Vec::new();
                    let mut pos = 0;
                    while pos < block.len() {
                        let token = block[pos];
                        pos += 1;
                        if token < 128 {
                            let end = pos + usize::from(token) + 1;
                            out.extend_from_slice(&block[pos..end]);
                            pos = end;
                        } else {
                            out.resize(out.len() + 257 - usize::from(token), block[pos]);
                            pos += 1;
                        }
                    }
                    out
                };
                let decoded = if shared {
                    let pair = 8 + 4 * index;
                    let head = u16::from_le_bytes(packed[pair..pair+2].try_into()?) as usize;
                    let body = u16::from_le_bytes(packed[pair+2..pair+4].try_into()?) as usize;
                    [read(head, 256), read(heads + body, 768)].concat()
                } else {
                    read(index, FRAME_BYTES)
                };
                assert_eq!(decoded, reference);
            }
        }
        Ok(())
    }
}
