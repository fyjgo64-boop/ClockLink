use crate::{board::Board, courses};
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::io::Write;
use std::path::Path;
use tempfile::NamedTempFile;

// Daily forecast dates follow the same calendar as the board RTC.
const FORECAST: &str = "https://api.open-meteo.com/v1/forecast?current=temperature_2m,relative_humidity_2m,weather_code&daily=weather_code,temperature_2m_max,temperature_2m_min,relative_humidity_2m_mean&timezone=Asia%2FShanghai&forecast_days=7";
const AIR: &str =
    "https://air-quality-api.open-meteo.com/v1/air-quality?current=us_aqi&timezone=Asia%2FShanghai";
const GEOCODER: &str = "https://geocoding-api.open-meteo.com/v1/search";
const SIMPLIFIED_CHINESE: u32 = 0x0200_0000;
const TRADITIONAL_CHINESE: u32 = 0x0400_0000;

#[derive(Clone, Deserialize, Serialize)]
pub struct Location {
    pub name: String,
    pub country_code: String,
    #[serde(default)]
    pub province: String,
    pub city: String,
    #[serde(default)]
    pub district: String,
    pub latitude: f64,
    pub longitude: f64,
}

impl Default for Location {
    fn default() -> Self {
        Self {
            name: "秦皇岛市".into(),
            country_code: "CN".into(),
            province: "河北省".into(),
            city: "秦皇岛市".into(),
            district: String::new(),
            latitude: 39.94,
            longitude: 119.60,
        }
    }
}

#[derive(Deserialize)]
struct SearchResponse {
    #[serde(default)]
    results: Vec<GeocodedPlace>,
}

#[derive(Deserialize)]
struct GeocodedPlace {
    name: String,
    country_code: Option<String>,
    admin1: Option<String>,
    admin2: Option<String>,
    admin3: Option<String>,
    feature_code: String,
    latitude: f64,
    longitude: f64,
}

impl Location {
    fn validate(&self) -> Result<()> {
        validate_country(&self.country_code)?;
        ensure!(
            !self.name.trim().is_empty() && !self.city.trim().is_empty(),
            "请选择有效的天气地点。"
        );
        ensure!(
            (-90.0..=90.0).contains(&self.latitude) && (-180.0..=180.0).contains(&self.longitude),
            "天气地点坐标无效。"
        );
        Ok(())
    }

    pub fn search(country_code: &str, query: &str) -> Result<Vec<Self>> {
        validate_country(country_code)?;
        let query = query.trim();
        ensure!(
            (2..=100).contains(&query.chars().count()),
            "请输入 2 至 100 个字符的地名。"
        );
        let client = courses::client()?.build()?;
        let lookup = |name: &str| -> Result<Vec<Location>> {
            let response: SearchResponse = client
                .get(GEOCODER)
                .query(&[
                    ("name", name),
                    ("countryCode", country_code),
                    ("language", "zh"),
                    ("count", "50"),
                ])
                .send()?
                .error_for_status()?
                .json()?;
            Ok(response
                .results
                .into_iter()
                .filter_map(|place| place.location(country_code))
                .collect())
        };
        let locations = lookup(query)?;
        if locations.is_empty() {
            let alternate = map_chinese(query, TRADITIONAL_CHINESE);
            if alternate != query {
                return lookup(&alternate);
            }
        }
        Ok(locations)
    }
}

impl GeocodedPlace {
    fn location(self, country_code: &str) -> Option<Location> {
        if self.country_code.as_deref() != Some(country_code) {
            return None;
        }
        let simplified = |text: String| map_chinese(&text, SIMPLIFIED_CHINESE);
        let name = simplified(self.name);
        let (city, district) = match self.feature_code.as_str() {
            "PPLX" | "ADM3" | "ADM4" => {
                let city = self
                    .admin3
                    .map(simplified)
                    .filter(|parent| parent != &name)
                    .or_else(|| self.admin2.map(simplified).filter(|parent| parent != &name));
                match city {
                    Some(city) => (city, name.clone()),
                    None => (name.clone(), String::new()),
                }
            }
            code if code.starts_with("PPL") || matches!(code, "ADM1" | "ADM2") => {
                (name.clone(), String::new())
            }
            _ => return None,
        };
        let location = Location {
            name,
            country_code: country_code.into(),
            province: self.admin1.map(simplified).unwrap_or_default(),
            city,
            district,
            latitude: self.latitude,
            longitude: self.longitude,
        };
        location.validate().ok().map(|_| location)
    }
}

#[cfg(windows)]
fn map_chinese(text: &str, flags: u32) -> String {
    use std::{ffi::c_void, ptr};

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn LCMapStringEx(
            locale: *const u16,
            flags: u32,
            source: *const u16,
            length: i32,
            target: *mut u16,
            capacity: i32,
            version: *const c_void,
            reserved: *const c_void,
            sort_handle: isize,
        ) -> i32;
    }

    if text.is_ascii() {
        return text.to_owned();
    }
    let locale = [
        b'z' as u16,
        b'h' as u16,
        b'-' as u16,
        b'C' as u16,
        b'N' as u16,
        0,
    ];
    let input: Vec<_> = text.encode_utf16().collect();
    let Ok(length) = i32::try_from(input.len()) else {
        return text.to_owned();
    };
    // The source length excludes the terminator. First ask Windows for the output size.
    let required = unsafe {
        LCMapStringEx(
            locale.as_ptr(),
            flags,
            input.as_ptr(),
            length,
            ptr::null_mut(),
            0,
            ptr::null(),
            ptr::null(),
            0,
        )
    };
    if required <= 0 {
        return text.to_owned();
    }
    let mut converted = vec![0; required as usize];
    let written = unsafe {
        LCMapStringEx(
            locale.as_ptr(),
            flags,
            input.as_ptr(),
            length,
            converted.as_mut_ptr(),
            required,
            ptr::null(),
            ptr::null(),
            0,
        )
    };
    if written == required {
        return String::from_utf16(&converted).unwrap_or_else(|_| text.to_owned());
    }
    text.to_owned()
}

#[cfg(not(windows))]
fn map_chinese(text: &str, _flags: u32) -> String {
    text.to_owned()
}

fn validate_country(code: &str) -> Result<()> {
    ensure!(
        code.len() == 2 && code.bytes().all(|letter| letter.is_ascii_uppercase()),
        "请选择有效的国家或地区。"
    );
    Ok(())
}

#[derive(Clone, Deserialize, Serialize)]
pub struct Day {
    pub date: String,
    pub high: i8,
    pub low: i8,
    pub humidity: u8,
    pub kind: u8,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct Weather {
    #[serde(default)]
    pub location: Location,
    pub temp_c: i8,
    pub humidity: u8,
    pub kind: u8,
    pub aqi: Option<u16>,
    #[serde(default)]
    pub days: Vec<Day>,
    pub fetched_at: f64,
}

impl Weather {
    pub fn load(path: &Path) -> Option<Self> {
        let value: Value = serde_json::from_slice(&std::fs::read(path).ok()?).ok()?;
        let mut weather = value
            .get("weather")
            .cloned()
            .unwrap_or_else(|| value.clone());
        if weather.get("kind").is_none() && weather.is_object() {
            weather["kind"] = Value::from(0);
        }
        if let Some(days) = value.get("days") {
            weather["days"] = days.clone();
        }
        serde_json::from_value(weather).ok()
    }

    pub fn save(&self, path: &Path) -> Result<()> {
        let directory = path.parent().context("天气缓存路径无效。")?;
        let mut temp = NamedTempFile::new_in(directory)?;
        serde_json::to_writer(&mut temp, self)?;
        temp.flush()?;
        temp.persist(path).context("无法保存本机天气。")?;
        Ok(())
    }

    pub fn fetch(location: Location) -> Result<Self> {
        location.validate()?;
        let client = courses::client()?.build()?;
        let coordinates = [
            ("latitude", location.latitude),
            ("longitude", location.longitude),
        ];
        let data: Value = client
            .get(FORECAST)
            .query(&coordinates)
            .send()?
            .error_for_status()?
            .json()?;
        let temp_c = temp(&data["current"]["temperature_2m"])?;
        let humidity = number(&data["current"]["relative_humidity_2m"])?.clamp(0, 100) as u8;
        let kind = icon(data["current"]["weather_code"].as_u64());
        let daily = &data["daily"];
        let mut days = Vec::with_capacity(7);
        for index in 0..7 {
            days.push(Day {
                date: daily["time"][index]
                    .as_str()
                    .context("预报日期缺失。")?
                    .to_owned(),
                high: temp(&daily["temperature_2m_max"][index])?,
                low: temp(&daily["temperature_2m_min"][index])?,
                humidity: number(&daily["relative_humidity_2m_mean"][index])?.clamp(0, 100) as u8,
                kind: icon(daily["weather_code"][index].as_u64()),
            });
        }
        let aqi = client
            .get(AIR)
            .query(&coordinates)
            .timeout(std::time::Duration::from_secs(5))
            .send()
            .and_then(reqwest::blocking::Response::error_for_status)
            .and_then(reqwest::blocking::Response::json::<Value>)
            .ok()
            .and_then(|value| value["current"]["us_aqi"].as_f64())
            .filter(|value| (0.0..=500.0).contains(value))
            .map(|value| value.round() as u16);
        Ok(Self {
            location,
            temp_c,
            humidity,
            kind,
            aqi,
            days,
            fetched_at: chrono::Utc::now().timestamp() as f64,
        })
    }

    pub fn sync(&self, board: &mut Board) -> Result<()> {
        ensure!(board.snapshot.supports("WX"), "当前固件不支持天气同步。");
        let clock = chrono::Utc::now().timestamp();
        let age = (clock - self.fetched_at as i64).clamp(0, 1800);
        let kind = compatible_kind(self.kind, &board.snapshot);
        let mut command = format!("WEATHER {} {} {kind} {age}", self.temp_c, self.humidity);
        if let Some(aqi) = self.aqi {
            command.push_str(&format!(" {aqi}"));
        }
        board.request(&command, "OK,WEATHER,")?;
        if board.snapshot.supports("BROWSE") && self.days.len() == 7 {
            for (index, day) in self.days.iter().enumerate() {
                let kind = compatible_kind(day.kind, &board.snapshot);
                board.request(
                    &format!(
                        "WXD {} {} {} {kind} {}",
                        index + 1,
                        day.low,
                        day.high,
                        day.humidity
                    ),
                    "OK,WXD,",
                )?;
            }
            board.request("WXCOMMIT", "OK,WXCOMMIT")?;
        }
        Ok(())
    }
}

fn number(value: &Value) -> Result<i16> {
    Ok(value.as_f64().context("天气数据缺少数值。")?.round() as i16)
}

fn temp(value: &Value) -> Result<i8> {
    Ok(number(value)?.clamp(-40, 60) as i8)
}

fn icon(code: Option<u64>) -> u8 {
    match code {
        Some(0) => 1,
        Some(1) => 8,
        Some(2) => 2,
        Some(3) => 7,
        Some(45 | 48) => 5,
        Some(51..=67 | 80..=82) => 3,
        Some(71..=77 | 85 | 86) => 4,
        Some(95..=99) => 6,
        _ => 0,
    }
}

fn compatible_kind(kind: u8, state: &crate::board::Snapshot) -> u8 {
    if state
        .info
        .get("WXK")
        .and_then(|value| value.parse::<u8>().ok())
        .unwrap_or(6)
        >= kind
    {
        kind
    } else if kind == 8 {
        1
    } else {
        2
    }
}
