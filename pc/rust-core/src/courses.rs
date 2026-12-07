use anyhow::{Context, Result, bail, ensure};
use chrono::{DateTime, Datelike, Duration, NaiveDateTime, TimeZone, Timelike, Utc};
use ical::{IcalParser, property::Property};
use reqwest::{Url, blocking::Client, redirect::Policy};
use rrule::{RRule, RRuleSet, Tz, Unvalidated};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeSet, HashSet};
use std::fs;
use std::io::{BufReader, Read, Write};
use std::path::Path;
use tempfile::NamedTempFile;

const FILE_LIMIT: u64 = 512 * 1024;
const MAX_LESSONS: usize = 4096;
pub const CAPACITY: usize = (4096 - 12) / 4;
const MINUTE: &str = "%Y-%m-%dT%H:%M";
const CHINA: Tz = Tz::Asia__Shanghai;

#[derive(Clone, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize)]
pub struct Lesson {
    pub start: String,
    pub title: String,
    #[serde(default)]
    pub room: String,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct Book {
    pub source: Option<String>,
    pub lead: u16,
    pub lessons: Vec<Lesson>,
}

impl Default for Book {
    fn default() -> Self {
        Self {
            source: None,
            lead: 10,
            lessons: Vec::new(),
        }
    }
}

#[derive(Serialize)]
pub struct PreviewLesson<'a> {
    pub start: &'a str,
    pub title: &'a str,
    pub room: &'a str,
    pub reminder: Option<String>,
    pub past: bool,
}

// All dates on the wire and in the board clock are in Beijing time.
pub fn now() -> NaiveDateTime {
    beijing(Utc::now())
}

pub fn beijing(utc: DateTime<Utc>) -> NaiveDateTime {
    utc.with_timezone(&CHINA).naive_local()
}

pub fn validate_lead(lead: u16) -> Result<()> {
    ensure!(lead <= 120, "提前提醒须为 0–120 分钟。");
    Ok(())
}

pub fn minute_key(date: NaiveDateTime) -> Result<u32> {
    ensure!(
        (2000..=2099).contains(&date.year()),
        "板卡支持 2000–2099 年的课表日期。"
    );
    Ok(((date.year() as u32 - 2000) << 20)
        | (date.month() << 16)
        | (date.day() << 11)
        | (date.hour() * 60 + date.minute()))
}

impl Book {
    pub fn load(path: &Path) -> Result<Self> {
        match fs::read(path) {
            Ok(data) => serde_json::from_slice(&data).context("本机课表无法读取，请重新导入。"),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(Self::default()),
            Err(error) => Err(error).context("无法访问本机课表。"),
        }
    }

    pub fn save(&self, path: &Path) -> Result<()> {
        let dir = path.parent().context("课表保存路径无效。")?;
        fs::create_dir_all(dir)?;
        let mut temp = NamedTempFile::new_in(dir)?;
        serde_json::to_writer(&mut temp, self)?;
        temp.flush()?;
        temp.persist(path).context("无法保存本机课表。")?;
        Ok(())
    }

    pub fn preview(&self, lead: u16, current: NaiveDateTime) -> Result<Vec<PreviewLesson<'_>>> {
        validate_lead(lead)?;
        let current_minute = current.with_second(0).unwrap().with_nanosecond(0).unwrap();
        let mut result: Vec<_> = self
            .lessons
            .iter()
            .filter_map(|row| {
                let date = NaiveDateTime::parse_from_str(&row.start, MINUTE).ok()?;
                let reminder = date - Duration::minutes(i64::from(lead));
                Some(PreviewLesson {
                    start: &row.start,
                    title: &row.title,
                    room: &row.room,
                    reminder: (reminder > current).then(|| reminder.format(MINUTE).to_string()),
                    past: date < current_minute,
                })
            })
            .collect();
        result.sort_by_key(|row| row.past);
        Ok(result)
    }

    pub fn keys(&self, lead: u16, current: NaiveDateTime) -> Result<Vec<u32>> {
        self.alarm_keys(lead, Some(current))
    }

    pub fn term_keys(&self, lead: u16) -> Result<Vec<u32>> {
        self.alarm_keys(lead, None)
    }

    fn alarm_keys(&self, lead: u16, since: Option<NaiveDateTime>) -> Result<Vec<u32>> {
        validate_lead(lead)?;
        let mut keys = BTreeSet::new();
        for lesson in &self.lessons {
            let start = NaiveDateTime::parse_from_str(&lesson.start, MINUTE)
                .context("本机课表含无效日期。")?;
            let alarm = start - Duration::minutes(i64::from(lead));
            if since.is_none_or(|now| alarm > now) {
                keys.insert(minute_key(alarm)?);
            }
        }
        ensure!(
            !keys.is_empty(),
            if since.is_some() {
                "没有尚未到点的提醒，请检查课程时间和提前量。"
            } else {
                "课表没有可下发的课程。"
            }
        );
        ensure!(
            keys.len() <= CAPACITY,
            "板卡最多保存 {CAPACITY} 个提醒，请按学期导入。"
        );
        Ok(keys.into_iter().collect())
    }
}

fn url_ok(url: &Url) -> bool {
    url.scheme() == "https"
        && url.host().is_some()
        && url.username().is_empty()
        && url.password().is_none()
        && url.fragment().is_none()
}

pub fn client() -> Result<reqwest::blocking::ClientBuilder> {
    Ok(Client::builder()
        .timeout(std::time::Duration::from_secs(20))
        .connect_timeout(std::time::Duration::from_secs(5))
        .user_agent("ClockLink timetable")
        .referer(false)
        .redirect(Policy::custom(|attempt| {
            if attempt.previous().len() >= 4 || !url_ok(attempt.url()) {
                attempt.error("Calendar redirect rejected")
            } else {
                attempt.follow()
            }
        })))
}

fn download(value: &str) -> Result<Vec<u8>> {
    let input = value.trim();
    ensure!(
        input.len() <= 4096 && !input.chars().any(char::is_whitespace),
        "请输入有效的课表订阅链接。"
    );
    let normalized = if input
        .get(..9)
        .is_some_and(|s| s.eq_ignore_ascii_case("webcal://"))
    {
        format!("https://{}", &input[9..])
    } else {
        input.to_owned()
    };
    let url = Url::parse(&normalized)
        .map_err(|_| anyhow::anyhow!("请输入 HTTPS 或 webcal 课表订阅链接。"))?;
    ensure!(url_ok(&url), "请输入 HTTPS 或 webcal 课表订阅链接。");
    // A subscription URL can contain a private access token. Keep it out of diagnostics.
    let response = client()?
        .build()?
        .get(url)
        .header("Accept", "text/calendar, application/octet-stream")
        .send()
        .and_then(reqwest::blocking::Response::error_for_status)
        .map_err(|_| anyhow::anyhow!("读取订阅失败，请检查网络或链接权限。"))?;
    read_limited(response)
}

fn read_limited(reader: impl Read) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    reader
        .take(FILE_LIMIT + 1)
        .read_to_end(&mut bytes)
        .context("无法读取完整课表。")?;
    ensure!(bytes.len() as u64 <= FILE_LIMIT, "课表文件超过 512 KiB。");
    Ok(bytes)
}

fn prop<'a>(properties: &'a [Property], name: &str) -> Option<&'a Property> {
    properties
        .iter()
        .find(|item| item.name.eq_ignore_ascii_case(name))
}

fn value<'a>(properties: &'a [Property], name: &str) -> Option<&'a str> {
    prop(properties, name).and_then(|item| item.value.as_deref())
}

fn param<'a>(property: &'a Property, name: &str) -> Option<&'a str> {
    property
        .params
        .as_ref()?
        .iter()
        .find(|(key, _)| key.eq_ignore_ascii_case(name))?
        .1
        .first()
        .map(String::as_str)
}

fn localize(property: &Property, value: &str, fallback: Tz) -> Result<DateTime<Tz>> {
    let value = value.split('/').next().unwrap_or("");
    let (zone, stamp) = if let Some(utc) = value.strip_suffix('Z') {
        (Tz::UTC, utc)
    } else {
        let zone = match param(property, "TZID") {
            Some("China Standard Time") => CHINA,
            Some(name) => Tz::Tz(
                name.parse()
                    .with_context(|| format!("课表时区无法识别：{name}"))?,
            ),
            None => fallback,
        };
        (zone, value)
    };
    let date = NaiveDateTime::parse_from_str(stamp, "%Y%m%dT%H%M%S")
        .context("课表包含无效日期或时间。")?;
    zone.from_local_datetime(&date)
        .earliest()
        .context("课表时间不在该时区的有效范围内。")
}

fn clean(value: &str, limit: usize) -> String {
    value
        .replace("\\n", " ")
        .replace("\\N", " ")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .take(limit)
        .collect()
}

fn read_ical(data: &[u8], current: NaiveDateTime) -> Result<Vec<Lesson>> {
    let bytes = data.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(data);
    let first = CHINA
        .from_local_datetime(&current)
        .single()
        .context("系统时间无效。")?;
    let last = first + Duration::days(183);
    let mut found = BTreeSet::new();
    for calendar in IcalParser::new(BufReader::new(bytes)) {
        let calendar = calendar.context("订阅未返回有效的 iCalendar 课表。")?;
        ensure!(
            calendar.events.len() <= MAX_LESSONS,
            "课表条目过多，请按学期导入。"
        );
        let fallback = value(&calendar.properties, "X-WR-TIMEZONE")
            .and_then(|name| name.parse::<chrono_tz::Tz>().ok())
            .map(Tz::Tz)
            .unwrap_or(CHINA);
        let mut overrides = HashSet::new();
        for event in &calendar.events {
            let Some(id) = prop(&event.properties, "RECURRENCE-ID") else {
                continue;
            };
            ensure!(
                param(id, "RANGE").is_none(),
                "课表含范围式调课，请导出展开后的课程日历。"
            );
            if let (Some(uid), Some(stamp)) = (value(&event.properties, "UID"), id.value.as_deref())
                && stamp.contains('T')
            {
                overrides.insert((uid, localize(id, stamp, fallback)?.timestamp()));
            }
        }
        for event in &calendar.events {
            let parts = &event.properties;
            if value(parts, "STATUS").is_some_and(|status| status.eq_ignore_ascii_case("CANCELLED"))
            {
                continue;
            }
            let Some(start) = prop(parts, "DTSTART") else {
                continue;
            };
            let Some(stamp) = start.value.as_deref().filter(|stamp| stamp.contains('T')) else {
                continue;
            };
            let base = localize(start, stamp, fallback)?;
            let uid = value(parts, "UID").unwrap_or("");
            let moved = prop(parts, "RECURRENCE-ID").is_some();
            let mut times = RRuleSet::new(base).rdate(base);
            for item in parts {
                let Some(pattern) = item.value.as_deref() else {
                    continue;
                };
                match item.name.to_ascii_uppercase().as_str() {
                    "RRULE" => {
                        ensure!(
                            ![
                                "SECONDLY",
                                "MINUTELY",
                                "HOURLY",
                                "BYSECOND=",
                                "BYMINUTE=",
                                "BYHOUR="
                            ]
                            .iter()
                            .any(|key| pattern.contains(key)),
                            "课表包含过密的重复日程。"
                        );
                        let rule: RRule<Unvalidated> =
                            pattern.parse().context("课表的重复规则无法识别。")?;
                        times = times.rrule(rule.validate(base).context("课表的重复规则无效。")?);
                    }
                    "RDATE" | "EXDATE" => {
                        for date in pattern.split(',') {
                            let parsed = localize(item, date, base.timezone())?;
                            times = if item.name.eq_ignore_ascii_case("RDATE") {
                                times.rdate(parsed)
                            } else {
                                times.exdate(parsed)
                            };
                        }
                    }
                    _ => {}
                }
            }
            let list = times
                .after(first - Duration::minutes(1))
                .before(last)
                .all((MAX_LESSONS + 1) as u16);
            ensure!(!list.limited, "课表出现次数过多，请按学期导入。");
            let title = clean(value(parts, "SUMMARY").unwrap_or("课程"), 160);
            let room = clean(value(parts, "LOCATION").unwrap_or(""), 120);
            for date in list.dates {
                if date < first - Duration::minutes(1)
                    || date > last
                    || (!moved && overrides.contains(&(uid, date.timestamp())))
                {
                    continue;
                }
                found.insert(Lesson {
                    start: date.with_timezone(&CHINA).format(MINUTE).to_string(),
                    title: title.clone(),
                    room: room.clone(),
                });
                ensure!(
                    found.len() <= MAX_LESSONS,
                    "课表出现次数过多，请按学期导入。"
                );
            }
        }
    }
    Ok(found.into_iter().collect())
}

#[derive(Deserialize)]
struct Ysu {
    format: String,
    term: String,
    lessons: Vec<Lesson>,
    scope: Option<YsuScope>,
}

#[derive(Deserialize)]
struct YsuScope {
    kind: String,
    name: String,
}

pub fn import(kind: &str, input: &str, lead: u16, current: NaiveDateTime) -> Result<Book> {
    validate_lead(lead)?;
    let (source, mut lessons) = match kind {
        "url" => (
            "在线日历".to_owned(),
            read_ical(&download(input)?, current)?,
        ),
        "file" => (
            "日历文件".to_owned(),
            read_ical(
                &read_limited(fs::File::open(input).context("无法打开课表文件。")?)?,
                current,
            )?,
        ),
        "ysu" => {
            ensure!(input.len() as u64 <= FILE_LIMIT, "教务课表数据过长。");
            let export: Ysu =
                serde_json::from_str(input).context("请粘贴燕大课表扩展复制的完整数据。")?;
            let term: Vec<_> = export.term.split('-').collect();
            ensure!(
                export.format == "clocklink-ysu-1"
                    && term.len() == 3
                    && term[..2]
                        .iter()
                        .all(|year| year.len() == 4
                            && year.bytes().all(|byte| byte.is_ascii_digit()))
                    && ["1", "2", "3"].contains(&term[2]),
                "燕大课表数据格式有误。"
            );
            ensure!(!export.lessons.is_empty(), "这份课表没有已排定时间的课程。");
            for row in &export.lessons {
                NaiveDateTime::parse_from_str(&row.start, MINUTE)
                    .context("燕大课表存在无效日期。")?;
            }
            let source = if let Some(scope) = export.scope {
                let kind = match scope.kind.as_str() {
                    "class" => "班级",
                    "room" => "教室",
                    _ => bail!("无法识别全校课表的来源，请重新用扩展复制。"),
                };
                let name = clean(&scope.name, 96);
                ensure!(!name.is_empty(), "全校课表缺少班级或教室名称。");
                format!("燕大 · {kind} {name} · {}", export.term)
            } else {
                format!("燕山大学 · {}", export.term)
            };
            (
                source,
                export
                    .lessons
                    .into_iter()
                    .map(|row| Lesson {
                        start: row.start,
                        title: clean(&row.title, 160),
                        room: clean(&row.room, 120),
                    })
                    .collect(),
            )
        }
        "sample" => {
            let class = current + Duration::seconds(150) + Duration::minutes(i64::from(lead));
            let calendar = format!(
                "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//ClockLink//Test//CN\r\nBEGIN:VEVENT\r\nUID:clocklink-test\r\nDTSTART;TZID=Asia/Shanghai:{}\r\nSUMMARY:课表闹钟测试\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
                class.format("%Y%m%dT%H%M00")
            );
            (
                "示例课表".to_owned(),
                read_ical(calendar.as_bytes(), current)?,
            )
        }
        _ => bail!("请选择课表导入来源。"),
    };
    if kind != "ysu" {
        let first = current.format(MINUTE).to_string();
        lessons.retain(|row| row.start >= first);
    }
    lessons.sort();
    lessons.dedup();
    ensure!(!lessons.is_empty(), "没有即将开始的定时课程。");
    ensure!(lessons.len() <= MAX_LESSONS, "课表条目过多，请按学期导入。");
    Ok(Book {
        source: Some(source),
        lead,
        lessons,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_selected_campus_source_and_creates_reminders() -> Result<()> {
        let current = NaiveDateTime::parse_from_str("2026-12-03T09:00", MINUTE)?;
        let data = r#"{"format":"clocklink-ysu-1","term":"2026-2027-1",
            "scope":{"kind":"class","name":"示例学院 · 示例班"},
            "lessons":[{"start":"2026-12-04T08:00","title":"示例课程","room":"教学楼"}]}"#;
        let book = import("ysu", data, 10, current)?;
        assert_eq!(
            book.source.as_deref(),
            Some("燕大 · 班级 示例学院 · 示例班 · 2026-2027-1")
        );
        assert_eq!(book.keys(10, current)?.len(), 1);
        Ok(())
    }

    #[test]
    fn keeps_past_ysu_lessons_and_only_schedules_future_reminders() -> Result<()> {
        let current = NaiveDateTime::parse_from_str("2026-12-03T09:00", MINUTE)?;
        let data = r#"{"format":"clocklink-ysu-1","term":"2026-2027-1",
            "lessons":[{"start":"2026-10-14T08:00","title":"过往课程","room":"教学楼"}]}"#;
        let mut book = import("ysu", data, 10, current)?;
        let history = book.preview(10, current)?;
        assert_eq!(history.len(), 1);
        assert!(history[0].past);
        assert!(history[0].reminder.is_none());
        assert!(book.keys(10, current).is_err());

        book.lessons.push(Lesson {
            start: "2026-12-04T08:00".into(),
            title: "下一节课".into(),
            room: String::new(),
        });
        let preview = book.preview(10, current)?;
        assert_eq!(preview[0].reminder.as_deref(), Some("2026-12-04T07:50"));
        assert!(preview[1].past);
        assert_eq!(book.keys(10, current)?.len(), 1);
        Ok(())
    }

    #[test]
    fn expands_alternating_weeks_and_timezones() -> Result<()> {
        let data = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:a\r\nDTSTART;TZID=Asia/Shanghai:20270104T080000\r\nRRULE:FREQ=WEEKLY;COUNT=3;INTERVAL=2\r\nEXDATE;TZID=Asia/Shanghai:20270118T080000\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nUID:b\r\nDTSTART:20270104T160500Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n";
        let today = NaiveDateTime::parse_from_str("2027-01-01T12:00", MINUTE)?;
        let result = read_ical(data, today)?;
        assert_eq!(
            result
                .iter()
                .map(|lesson| lesson.start.as_str())
                .collect::<Vec<_>>(),
            ["2027-01-04T08:00", "2027-01-05T00:05", "2027-02-01T08:00"]
        );
        Ok(())
    }
}
