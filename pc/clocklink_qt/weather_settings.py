import json

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QLineEdit

from .artwork import Glass
from .dashboard_parts import box
from .resources import desktop_paths
from .style import WorkbenchCombo, button, label


DEFAULT_LOCATION = {"country_code": "CN", "province": "河北省", "city": "秦皇岛市"}


class WeatherSettings(Glass):
    def __init__(self, motion, backend, report):
        super().__init__(motion, "card", 4)
        self.backend = backend
        self.report = report
        self.board = None
        self.weather = None
        self.initialized = False
        self.busy = False
        self.areas = {}
        resources, _ = desktop_paths()
        places = json.loads((resources / "weather_data" / "locations.json").read_text(encoding="utf-8"))
        self.countries = places["countries"]
        self.china = places["china"]

        layout = box(self, 18, 9)
        head = QHBoxLayout()
        head.addWidget(label("天气地点", "heading"))
        head.addStretch()
        self.query = QLineEdit(maxLength=100)
        self.query.setAccessibleName("搜索城市或区县")
        self.query.setPlaceholderText("搜索城市或区县，支持中文和原名")
        self.query.setMinimumWidth(240)
        self.query.textChanged.connect(self.update_actions)
        self.query.returnPressed.connect(self.search)
        self.lookup = button("搜索", self.search, role="quiet")
        head.addWidget(self.query)
        head.addWidget(self.lookup)
        layout.addLayout(head)

        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(4)
        self.country, self.province, self.city, self.district = (WorkbenchCombo() for _ in range(4))
        fields = (self.country, self.province, self.city, self.district)
        for col, (text, combo) in enumerate(zip(("国家/地区", "省/州", "市", "区/县"), fields)):
            caption = label(text, "muted")
            caption.setBuddy(combo)
            combo.setAccessibleName(text)
            combo.setMinimumContentsLength(8)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            form.addWidget(caption, 0, col)
            form.addWidget(combo, 1, col)
            form.setColumnStretch(col, 1)
        layout.addLayout(form)

        foot = QHBoxLayout()
        self.note = label("选好地点后刷新预报。", "muted")
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.refresh = button("刷新并同步", self.refresh_weather, primary=True)
        foot.addWidget(self.note, 1)
        foot.addWidget(self.refresh)
        layout.addLayout(foot)

        self.fill(self.country, [(name, code) for code, name in self.countries.items()], "CN")
        self.country.currentIndexChanged.connect(self.country_changed)
        self.province.currentIndexChanged.connect(lambda: self.select_province())
        self.city.currentIndexChanged.connect(lambda: self.select_city())
        self.district.currentIndexChanged.connect(self.update_actions)
        self.country_changed(location=DEFAULT_LOCATION)

    @staticmethod
    def fill(combo, entries, selected=None):
        with QSignalBlocker(combo):
            combo.clear()
            for name, value in entries:
                combo.addItem(name, value)
            if combo.count() == 0:
                combo.addItem("—")
            index = combo.findData(selected) if selected is not None else -1
            combo.setCurrentIndex(max(0, index))

    def country_changed(self, _=0, *, location=None):
        domestic = self.country.currentData() == "CN"
        self.query.clear()
        self.query.setVisible(not domestic)
        self.lookup.setVisible(not domestic)
        self.note.setText(self.current_forecast())
        if domestic:
            self.set_areas(self.china, location)
        else:
            self.set_results([location] if location else [])

    def set_areas(self, areas, location=None):
        self.areas = areas
        location = location or {}
        self.fill(self.province, [(name or "—", name) for name in areas], location.get("province"))
        self.select_province(location.get("city"), location.get("district"))

    def select_province(self, city=None, district=None):
        cities = self.areas.get(self.province.currentData(), {})
        self.fill(self.city, [(name, name) for name in cities], city)
        self.select_city(district)

    def select_city(self, district=None):
        city = self.city_entry()
        districts = [("全市", "")] if city.get("center") else []
        districts.extend((name, name) for name in city.get("districts", {}))
        self.fill(self.district, districts, district)
        self.update_actions()

    def city_entry(self):
        cities = self.areas.get(self.province.currentData(), {})
        return cities.get(self.city.currentData(), {})

    def selection(self):
        city = self.city_entry()
        district = self.district.currentData()
        point = city.get("districts", {}).get(district) if district else city.get("center")
        if point is None:
            return None
        city_name = self.city.currentData()
        return {
            "name": f"{city_name} {district}" if district else city_name,
            "country_code": self.country.currentData(),
            "province": self.province.currentData(),
            "city": city_name,
            "district": district or "",
            "latitude": point[0],
            "longitude": point[1],
        }

    def set_results(self, results):
        areas = {}
        for place in results:
            cities = areas.setdefault(place["province"], {})
            city = cities.setdefault(place["city"], {"center": None, "districts": {}})
            point = [place["latitude"], place["longitude"]]
            if district := place["district"]:
                city["districts"].setdefault(district, point)
            elif city["center"] is None:
                city["center"] = point
        self.set_areas(areas, results[0] if results else None)

    def update_actions(self, *_):
        enabled = self.backend.available and not self.busy
        self.country.setEnabled(not self.busy)
        self.query.setEnabled(enabled)
        self.lookup.setEnabled(enabled and self.country.currentData() != "CN" and len(self.query.text().strip()) >= 2)
        for combo in (self.province, self.city, self.district):
            combo.setEnabled(not self.busy and combo.count() > 1)
        self.refresh.setEnabled(enabled and self.selection() is not None)

    def search(self):
        if not self.lookup.isEnabled():
            return
        self.busy = True
        self.update_actions()
        self.note.setText("正在查找地点…")
        self.backend.call("weather_cities", self.search_done,
                          country_code=self.country.currentData(), query=self.query.text())

    def search_done(self, ok, result):
        self.busy = False
        if ok:
            self.set_results(result)
            self.note.setText("选择搜索结果后刷新预报。" if result else "未找到地点，可试试原名或附近城市。")
        else:
            self.report(str(result))
            self.note.setText("搜索失败，请检查网络后重试。")
        self.update_actions()

    def set_state(self, board, weather):
        self.board, self.weather = board, weather
        if self.backend.available and not self.initialized:
            self.initialized = True
            location = (weather or {}).get("location", DEFAULT_LOCATION)
            index = self.country.findData(location["country_code"])
            if index >= 0:
                with QSignalBlocker(self.country):
                    self.country.setCurrentIndex(index)
                self.country_changed(location=location)
        self.update_actions()

    def location_name(self, location):
        country = self.countries.get(location["country_code"], location["country_code"])
        path = (country, location.get("province"), location.get("city"), location.get("district"))
        return " / ".join(dict.fromkeys(part for part in path if part))

    def current_forecast(self):
        if self.weather:
            location = self.weather.get("location", DEFAULT_LOCATION)
            return f"当前预报 · {self.location_name(location)}"
        return "选好地点后刷新预报。"

    def refresh_weather(self):
        location = self.selection()
        if self.busy or location is None:
            return
        self.busy = True
        self.update_actions()
        name = self.location_name(location)
        self.note.setText(f"正在获取天气 · {name}")
        self.backend.call("weather", lambda ok, result: self.weather_done(ok, result, name), location=location)

    def weather_done(self, ok, result, name):
        if not ok:
            self.report(str(result))
            self.finish(f"更新失败 · {self.current_forecast()}")
        elif self.board and self.board["info"].get("WX") == "1":
            self.note.setText(f"正在同步到设备 · {name}")
            self.backend.call("sync_weather", lambda success, error: self.sync_done(success, error, name))
        else:
            state = "连接设备后可同步" if not self.board else "当前固件未提供天气同步"
            self.finish(f"预报已更新 · {name} · {state}")

    def sync_done(self, ok, result, name):
        if not ok:
            self.report(str(result))
        state = "已同步到设备" if ok else "预报已更新，同步失败"
        self.finish(f"{state} · {name}")

    def finish(self, notice):
        self.busy = False
        self.note.setText(notice)
        self.update_actions()
