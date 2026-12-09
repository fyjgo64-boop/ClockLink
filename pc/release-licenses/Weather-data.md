# 天气地名和天气服务

- 省、市、区县地名及代表坐标来自 [AreaCity-JsSpider-StatsGov](https://github.com/xiangyuecn/AreaCity-JsSpider-StatsGov) 的 `ok_geo.csv` 2025.251231.260403 版。ClockLink 提取地名和中心点，整理直辖市与省级直辖区县的选择层级，并将坐标近似转换为 WGS84，用于天气查询。许可见 `AreaCity-MIT.txt`。
- 国家和地区代码取自 [GeoNames](https://www.geonames.org/export/) 的 `countryInfo.txt`，采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。中文显示名称取自 [Unicode CLDR 47](https://github.com/unicode-org/cldr-json/tree/47.0.0)，许可见 `Unicode-CLDR.txt`。
- 地名搜索、天气预报、空气质量由 [Open-Meteo](https://open-meteo.com/) 提供。在线地名数据基于 [GeoNames](https://www.geonames.org/)。
