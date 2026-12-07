use crate::{board::Board, courses};
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::path::Path;

const FORECAST: &str = "https://api.open-meteo.com/v1/forecast?latitude=39.94&longitude=119.60&current=temperature_2m,relative_humidity_2m,weather_code&daily=weather_code,temperature_2m_max,temperature_2m_min,relative_humidity_2m_mean&timezone=Asia%2FShanghai&forecast_days=7";
const AIR: &str = "https://air-quality-api.open-meteo.com/v1/air-quality?latitude=39.94&longitude=119.60&current=us_aqi&timezone=Asia%2FShanghai";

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

    pub fn fetch() -> Result<Self> {
        let client = courses::client()?.build()?;
        let data: Value = client.get(FORECAST).send()?.error_for_status()?.json()?;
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
            .timeout(std::time::Duration::from_secs(5))
            .send()
            .and_then(reqwest::blocking::Response::error_for_status)
            .and_then(reqwest::blocking::Response::json::<Value>)
            .ok()
            .and_then(|value| value["current"]["us_aqi"].as_f64())
            .filter(|value| (0.0..=500.0).contains(value))
            .map(|value| value.round() as u16);
        Ok(Self {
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
