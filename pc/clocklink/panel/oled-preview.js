/* The dashboard's 1-bit preview uses the same atlas and clock anchors as the board. */
(() => {
  "use strict";
  const poses = [[4, 18, 120, 29], [55, 2, 70, 14], [3, 2, 70, 14], [55, 2, 70, 14],
                 [4, 1, 120, 29], [64, 4, 62, 14], [55, 2, 70, 14], [55, 2, 70, 14]];
  const ringPage = 6, todayPage = 7;
  const mainPage = page => page === 0 || page === 4 || page === 5 || page === todayPage;
  const switchMs = 340; // RENDER_SWITCH_MS in the firmware.
  const left = [0, 19, 43, 62, 86, 104], widths = [17, 17, 17, 17, 16, 16];
  const period = 2560;
  const colonFull = 4;
  const colonMasks = [[0, 0x001, 0x011, 0x013, 0x01b], [0, 0x010, 0x092, 0x0ba, 0x1ff]];
  const cardTop = 17, cardHeight = 43, cardSlideMs = 196;
  const forecastCycle = 7 * cardHeight;
  const idleScrollPeriod = 5000, idleScrollStep = 160;
  const classicHeaderY = 3, classicFooterY = 52, orbitTravel = 118, orbitLegMs = 200;
  const alarmWipeMs = 320, alarmWipeReturnMs = 2800;
  const alarmInset = [6, 3, 2, 1];
  const side = ClockLinkCn.side;
  const pad = n => String(n).padStart(2, "0");
  const clip = (v, lo, hi) => Math.min(Math.max(v, lo), hi);
  const createFrame = () => new Uint8Array(1024);

  function pixel(frame, x, y, on = 1) {
    if (x < 0 || x > 127 || y < 0 || y > 63) return;
    const byte = (y >> 3) * 128 + x, bit = 1 << (y & 7);
    if (on) frame[byte] |= bit;
    else frame[byte] &= ~bit;
  }

  function rect(frame, x, y, w, h, on = 1) {
    for (let row = 0; row < h; row++) {
      for (let col = 0; col < w; col++) pixel(frame, x + col, y + row, on);
    }
  }

  function textWidth(value) {
    return [...value].reduce((sum, letter, i, letters) => sum + cellWidth(letter) + hanGap(letter, letters[i + 1]), 0);
  }

  const cellWidth = letter => letter.charCodeAt(0) < 128 ? 6 : side;
  const hanGap = (letter, next) => cellWidth(letter) === side && next && cellWidth(next) === side ? 1 : 0;

  function labelGlyph(letter, font) {
    const c = letter.charCodeAt(0);
    return font.pcLabels?.[letter] ?? ClockLinkArt.labels[(c >= 32 && c <= 126 ? c : 63) - 32];
  }

  function text(frame, x, y, value, on, font, center = false) {
    const letters = [...value];
    let runEnd = 0;
    let drawY = y;
    for (let i = 0; i < letters.length; i++) {
      const letter = letters[i];
      const step = cellWidth(letter);
      if (x >= 128) break;
      if (center && i === runEnd) {
        let ink = 0;
        while (runEnd < letters.length && cellWidth(letters[runEnd]) === step) {
          const current = letters[runEnd++];
          const pages = ClockLinkCn.glyphs[font.cjk][current];
          if (pages) {
            for (let col = 0; col < side; col++) ink |= pages[col] | pages[col + side] << 8;
          } else {
            for (const column of labelGlyph(current, font)) ink |= column << ((side - 8) / 2);
          }
        }
        let top = 0, bottom = side - 1;
        if (ink) {
          while (!(ink & 1 << top)) top++;
          while (!(ink & 1 << bottom)) bottom--;
        }
        drawY = y + ((side - 1 - top - bottom) >> 1);
      }
      const pages = ClockLinkCn.glyphs[font.cjk][letter];
      if (pages) {
        for (let row = 0; row < side; row++) {
          const start = (row >> 3) * side, bit = 1 << (row & 7);
          for (let col = 0; col < side; col++) {
            if (pages[start + col] & bit) pixel(frame, x + col, drawY + row, on);
          }
        }
      } else {
        const tile = labelGlyph(letter, font);
        for (let col = 0; col < 6; col++) {
          for (let row = 0; row < 8; row++) {
            if (tile[col] & (1 << row)) pixel(frame, x + col, drawY + (side - 8) / 2 + row, on);
          }
        }
      }
      x += step + hanGap(letter, letters[i + 1]);
    }
  }

  const ruleVisible = (y, phase) => phase < 0 || phase === (y < 32 ? 0 : 2);

  function line(frame, x, y, endX, endY) {
    const dx = Math.abs(endX - x), dy = Math.abs(endY - y);
    const sx = x < endX ? 1 : -1, sy = y < endY ? 1 : -1;
    let error = dx - dy;
    for (;;) {
      pixel(frame, x, y);
      if (x === endX && y === endY) return;
      const twice = 2 * error;
      if (twice > -dy) { error -= dy; x += sx; }
      if (twice < dx) { error += dx; y += sy; }
    }
  }

  const dialQuarter = [0, 7, 13, 20, 26, 32, 38, 43, 48, 52, 55, 58, 61, 63, 64, 64];
  function dialSample(tick) {
    const half = tick % 30;
    return (tick % 60 < 30 ? 1 : -1) * dialQuarter[Math.min(half, 30 - half)];
  }

  function dialSine(phase) {
    const tick = phase >> 4, a = dialSample(tick);
    return a * 16 + (dialSample(tick + 1) - a) * (phase & 15);
  }

  function quartzRay(frame, phase, inner, outer, thick = false) {
    const x = dialSine(phase), y = -dialSine(phase + 240);
    const point = (axis, radius) => 31 + ((axis * radius + 512) >> 10);
    const x0 = point(x, inner), y0 = point(y, inner), x1 = point(x, outer), y1 = point(y, outer);
    line(frame, x0, y0, x1, y1);
    if (thick) {
      const step = Number(y * y > x * x);
      line(frame, x0 + step, y0 + 1 - step, x1 + step, y1 + 1 - step);
    }
  }

  function nativeTiles(font, w, h) { return font.pc?.[`${w}x${h}`]; }

  function paintRows(frame, x, y, w, rows, shift = 0) {
    rows.forEach((bits, row) => {
      for (let col = 0; col < w; col++) {
        if (bits & (1 << (col + shift))) pixel(frame, x + col, y + row);
      }
    });
  }

  function nativeColon(frame, center, y, w, h, font, level) {
    const rows = nativeTiles(font, w, h)?.[11];
    if (!rows) return false;
    const span = rows.reduce((ink, bits) => ink | bits, 0);
    if (span) {
      const shift = 31 - Math.clz32(span & -span);
      const inkWidth = 32 - Math.clz32(span) - shift;
      let image = rows;
      if (level < colonFull) {
        const mask = colonMasks[Number(inkWidth > 2)][level];
        let dotRow = 0;
        image = rows.map(bits => {
          if (bits) return bits & (((mask >> (3 * dotRow++)) & 7) << shift);
          dotRow = 0;
          return 0;
        });
      }
      paintRows(frame, center - Math.floor(inkWidth / 2), y, inkWidth, image, shift);
    }
    return true;
  }

  function clockDot(frame, x, y, size, level) {
    const mask = colonMasks[Number(size > 2)][level];
    const rows = Array.from({length: size}, (_, row) => (mask >> (3 * row)) & 7);
    paintRows(frame, x, y, size, rows);
  }

  function scaledDigit(frame, x, y, w, h, char, font) {
    const digit = char === "-" ? 10 : Number(char);
    const native = nativeTiles(font, w, h)?.[digit];
    if (native) {
      paintRows(frame, x, y, w, native);
      return;
    }
    const tile = font.digits[digit];
    for (let row = 0; row < h; row++) {
      const bits = tile[Math.floor((2 * row + 1) * 22 / (2 * h))];
      for (let col = 0; col < w; col++) {
        if (bits & (1 << Math.floor((2 * col + 1) * 14 / (2 * w)))) pixel(frame, x + col, y + row);
      }
    }
  }

  function drawValue(frame, x, y, label, w, h, font) {
    for (const digit of label) {
      if (digit === ":") {
        if (!nativeColon(frame, x + 3, y, w, h, font, colonFull)) {
          rect(frame, x + 2, y + Math.floor(h / 3), 2, 2);
          rect(frame, x + 2, y + Math.floor(2 * h / 3), 2, 2);
        }
        x += 9;
      } else {
        scaledDigit(frame, x, y, w, h, digit, font);
        x += w + 2;
      }
    }
  }

  function weatherIcon(frame, x, y, kind) {
    const rows = ClockLinkArt.weather[kind - 1];
    if (rows) paintRows(frame, x, y, 24, rows);
  }

  function dayLabel(base, index) {
    const date = new Date(base + "T00:00:00Z");
    if (!Number.isFinite(date.getTime())) return "--/--";
    date.setUTCDate(date.getUTCDate() + index);
    return pad(date.getUTCMonth() + 1) + "/" + pad(date.getUTCDate());
  }

  function clipCards(frame, rule) {
    frame.fill(0, 0, 256);
    for (let x = 0; x < 128; x++) {
      frame[256 + x] &= 0xfe;
      frame[896 + x] &= 0x0f;
    }
    rule(frame, 16);
  }

  function body(face, value, font, offset, idleAge, dial, phase, swapped) {
    const frame = createFrame();
    const cn = value.english ? ClockLinkCn.english : ClockLinkCn.words;
    const write = (x, y, label, ink = 1) => text(frame, x, y, label, ink, font);
    const rule = (image, y) => { if (ruleVisible(y, phase)) rect(image, 3, y, 122, 1); };
    const right = (edge, y, label) => write(edge - textWidth(label), y, label);
    const title = (label, x = 4) => swapped ? right(125, 3, label) : write(x, 3, label);
    const aligned = (x, y, label) => text(frame, x, y, label, 1, font, true);
    const center = (middle, y, label) => aligned(middle - (textWidth(label) >> 1), y, label);
    const temp = cn.indoor + value.indoor + cn.celsius;
    if (value.courseRing) {
      const {hour, minute, remaining} = value.courseRing;
      title(`CLASS ${pad(remaining)}`);
      rule(frame, 16);
      drawValue(frame, 23, 20, `${pad(hour)}:${pad(minute)}`, 16, 25, font);
      rule(frame, 48);
      if (ruleVisible(49, phase)) rect(frame, 3, 49, Math.floor(122 * Math.min(60, remaining) / 60), 1);
      write(40, 52, "1-5 ");
      write(64, 52, cn.stop_ring);
    } else if (face === 3) {
      if (value.todayBitmap) {
        for (let i = 0; i < frame.length; i++) frame[i] = parseInt(value.todayBitmap.slice(i * 2, i * 2 + 2), 16);
        if (swapped) for (const base of [0, 128]) {
          frame.copyWithin(base + 73, base, base + 55);
          frame.fill(0, base, base + 55);
        }
        for (const y of [19, 41]) if (!ruleVisible(y, phase)) rect(frame, 3, y, 122, 1, 0);
      } else {
        title("DAY", 3);
        rule(frame, 19);
        center(64, 33, "Sync in ClockLink");
      }
      return frame;
    } else if (face === 0 && dial === 2) {
      for (let tick = 0; tick < 12; tick++) quartzRay(frame, tick * 80, tick % 3 ? 26 : 24, 29);
      if (value.valid) {
        quartzRay(frame, ((value.hour24 ?? value.hour) % 12) * 80 + Math.floor(value.minute * 4 / 3), 0, 15, true);
        quartzRay(frame, value.minute * 16 + Math.floor(value.second * 4 / 15), 0, 22, true);
        quartzRay(frame, value.second * 16, -5, 26);
        rect(frame, 30, 30, 3, 3);
      }
      if (ruleVisible(20, phase)) rect(frame, 65, 20, 61, 1);
      center(95, 26, value.valid && value.date ? value.date.slice(5).replace("-", "/") : "--/--");
      center(95, 45, value.indoor + cn.celsius);
      return frame;
    }
    if (face || dial === 0) rule(frame, 16);
    if (face === 1) {
      const wx = value.weather;
      if (wx?.days?.length === 7 && (value.forecastDay ?? 0) < 7) {
        const forecastDate = wx.date || wx.days[0]?.date || (value.valid ? value.date : "");
        const cached = !value.valid || forecastDate !== value.date;
        let top = cardTop - offset % cardHeight;
        for (let day = Math.floor(offset / cardHeight); top < cardTop + cardHeight; day = (day + 1) % 7, top += cardHeight) {
          const forecast = wx.days[day];
          const date = dayLabel(forecastDate, day);
          if (cached) {
            const label = `${date} ${cn.cached}`;
            write((128 - textWidth(label)) >> 1, top, label);
          } else {
            write(49, top + 1, date);
          }
          write(4, top + 1, cn.low);
          right(124, top + 1, cn.high);
          weatherIcon(frame, 52, top + 10, forecast.kind);
          const low = String(forecast.low), high = String(forecast.high);
          drawValue(frame, 26 - 8 * low.length, top + 13, low, forecast.low < -9 ? 11 : 14, 28, font);
          drawValue(frame, 104 - 8 * high.length, top + 13, high, forecast.high < -9 ? 11 : 14, 28, font);
          center(64, top + 31, cn[`wx_kind_${forecast.kind}`] || "--");
        }
        clipCards(frame, rule);
        const dayIndex = Math.round(offset / cardHeight) % 7;
        let heading = cn.forecast;
        if (phase >= 0) {
          const first = new Date(forecastDate + "T00:00:00Z");
          if (Number.isFinite(first.getTime())) {
            const index = (first.getUTCDay() + dayIndex) % 7;
            const weekdays = value.english
              ? ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
              : [cn.sunday, cn.monday, cn.tuesday, cn.wednesday, cn.thursday, cn.friday, cn.saturday];
            heading = weekdays[index];
          }
          if (swapped) right(127, 3, heading);
          else write(1, 3, heading);
        } else title(heading);
        if (phase < 0) {
          for (let day = 0; day < 7; day++) rect(frame, 39 + day * 8, 63, 2, 1);
          const marker = Math.round(offset * 8 / cardHeight);
          const width = Math.min(6, 56 - marker);
          rect(frame, 37 + marker, 61, width, 2);
          rect(frame, 37, 61, 6 - width, 2);
        }
        return frame;
      }
      title(cn.weather);
      if (wx && ClockLinkArt.weather[wx.kind - 1]) {
        weatherIcon(frame, 8, 19, wx.kind);
      } else {
        rect(frame, 10, 23, 19, 17);
        rect(frame, 11, 24, 17, 15, 0);
        write(17, 27, "?");
      }
      if (value.valid) write(5, 39, value.date.slice(5).replace("-", "/"));
      const outside = wx && Number.isFinite(wx.temp_c);
      if (outside) {
        const digits = String(wx.temp_c);
        drawValue(frame, 98 - 16 * digits.length, 20, digits, 14, 28, font);
        write(101, 20, cn.outdoor);
        write(109, 36, cn.celsius);
      } else write(51, 30, temp);
      rule(frame, 50);
      write(4, 52, `${cn.humidity}${wx?.humidity ?? "--"}%`);
      right(124, 52, `${cn.air}${wx?.aqi ?? "--"}`);
    } else if (face === 2) {
      const alarms = value.alarms || [];
      let top = cardTop - offset % cardHeight;
      const panelHeight = cardHeight - 4;
      const retreat = alarmRetreat(idleAge, panelHeight);
      for (let i = Math.floor(offset / cardHeight); top < cardTop + cardHeight && i < alarms.length; i++, top += cardHeight) {
        const alarm = alarms[i];
        write(8, top + 15, String(i + 1));
        right(117, top + 15, alarm.enabled ? cn.on : cn.off);
        drawValue(frame, 17, top + 9, pad(alarm.hour) + ":" + pad(alarm.minute), 16, 25, font);
        for (let row = 0; row < panelHeight - retreat; row++) {
          const y = top + 2 + row;
          if (y < cardTop || y >= cardTop + cardHeight) continue;
          const inset = alarmInset[Math.min(row, panelHeight - 1 - row)] ?? 0;
          const page = (y >> 3) * 128, bit = 1 << (y & 7);
          for (let x = 3 + inset; x < 121 - inset; x++) frame[page + x] ^= bit;
        }
      }
      clipCards(frame, rule);
      const number = (alarms.length ? Math.round(offset / cardHeight) + 1 : 0) + "/" + alarms.length;
      if (swapped) {
        write(3, 3, cn.alarm);
        write(35, 3, number);
      } else {
        right(125, 3, cn.alarm);
        right(93, 3, number);
      }
      if (alarms.length > 1) {
        if (phase === 1 || phase < 0) rect(frame, 125, 19, 1, 39);
        rect(frame, 124, 19 + Math.round(offset * 31 / ((alarms.length - 1) * cardHeight)), 3, 8);
      }
    } else {
      const date = value.valid ? value.date.replace(/-/g, ".") : cn.sync_first;
      const alarm = value.alarm;
      const alarmLabel = (value.english ? "AL " : cn.alarm) +
        (alarm?.enabled ? `${pad(alarm.hour)}:${pad(alarm.minute)}` : cn.off);
      if (dial === 1) {
        rule(frame, 31);
        rule(frame, 47);
        if (ruleVisible(49, phase)) rect(frame, 69, 49, 1, 13);
        center(value.valid ? 34 : 64, 34, date);
        if (value.valid) {
          center(82, 34, value.weekday);
          center(113, 34, value.suffix);
          rect(frame, 3, 30, Math.floor(122 * value.second / 59), 1);
        }
        center(34, 50, temp);
        center(99, 50, alarmLabel);
      } else {
        const [shift, dateY] = classicOrbit(idleAge);
        const infoY = classicHeaderY + classicFooterY - dateY;
        aligned(4 + shift, dateY, date);
        if (value.valid) {
          aligned(72 + shift, dateY, value.weekday);
          aligned(124 + shift - textWidth(value.suffix), dateY, value.suffix);
        }
        rule(frame, 49);
        if (value.valid && ruleVisible(50, phase)) rect(frame, 3, 50, Math.floor(122 * value.second / 59), 1);
        aligned(2 - shift, infoY, temp);
        aligned(126 - shift - textWidth(alarmLabel), infoY, alarmLabel);
      }
    }
    return frame;
  }

  function eased(elapsed, duration) {
    const step = Math.floor(clip(elapsed * 256 / duration, 0, 256));
    return (step * step * (768 - 2 * step) + 32768) >> 16;
  }

  function breathingColon(now) {
    const phase = now % 500;
    const t = Math.min(phase, 500 - phase);
    return colonFull - ((eased(t, 250) * colonFull + 128) >> 8);
  }

  function transition(old, next, elapsed, direction, horizontal) {
    const t = eased(elapsed, switchMs);
    if (horizontal) {
      const columns = (t * 128 + 128) >> 8;
      const start = direction > 0 ? columns : 0;
      for (let page = 0; page < 8; page++) {
        const begin = page * 128 + start;
        next.set(old.subarray(begin, begin + 128 - columns), begin);
      }
      return t;
    }
    const rows = (t * 64 + 128) >> 8;
    const edge = direction > 0 ? 64 - rows : rows;
    for (let page = 0; page < 8; page++) {
      const top = (1 << clip(edge - 8 * page, 0, 8)) - 1;
      const keepOld = direction > 0 ? top : 255 ^ top;
      for (let col = 0; col < 128; col++) {
        const index = page * 128 + col;
        next[index] = (old[index] & keepOld) | (next[index] & ~keepOld);
      }
    }
    return t;
  }

  function wrap(angle) { return (angle + period) % period; }

  function drawWheel(frame, x, y, w, h, fontWidth, wheel, font) {
    if (wheel.goal === 10) {
      scaledDigit(frame, x + Math.floor((w - fontWidth) / 2), y, fontWidth, h, "-", font);
      return;
    }
    const native = nativeTiles(font, fontWidth, h);
    if (native && wheel.shown % 256 === 0) {
      paintRows(frame, x + Math.floor((w - fontWidth) / 2), y, fontWidth, native[wheel.shown / 256]);
      return;
    }
    const tileHeight = native ? h : 22, tileWidth = native ? fontWidth : 14;
    // Match the fixed-point drum projection in app_render.c.
    for (let row = 0; row < h; row++) {
      const v = 2 * row + 1 - h;
      const q = Math.floor((Math.abs(v) * 256 + Math.floor(h / 2)) / h);
      const index = q >> 3, fraction = q & 7;
      const blend = i => (ClockLinkArt.drumAperture[index][i] * (8 - fraction)
        + ClockLinkArt.drumAperture[index + 1][i] * fraction + 4) >> 3;
      const angle = blend(0), loss = blend(1);
      const sample = wrap(wheel.shown + (v < 0 ? -angle : angle) + 128);
      const band = (sample & 255) - 128;
      const texture = ClockLinkArt.drumTexture[Math.abs(band)];
      if (!texture) continue;
      const sy = ((256 + (band < 0 ? -texture[0] : texture[0])) * tileHeight) >> 9;
      const bits = (native ?? font.digits)[sample >> 8][sy];
      if (!bits) continue;
      const faceScale = 256 - texture[1];
      const span = Math.floor((fontWidth * (256 - loss) + Math.floor(faceScale / 2)) / faceScale);
      const start = Math.trunc((w - span) / 2);
      for (let col = Math.max(0, start); col < Math.min(w, start + span); col++) {
        const sx = Math.floor((2 * (col - start) + 1) * tileWidth / (2 * span));
        if (bits & (1 << sx)) pixel(frame, x + col, y + row);
      }
    }
  }

  function advanceWheel(wheel, value, now, direction, animate) {
    if (!animate || value === 10 || wheel.goal === 10) {
      wheel.goal = value;
      wheel.shown = value * 256;
      wheel.duration = 0;
      return;
    }
    if (value !== wheel.goal) {
      let distance = value * 256 - wheel.shown;
      if (direction > 0) distance = wrap(distance);
      else if (direction < 0) distance = -wrap(-distance);
      else if (distance > period / 2) distance -= period;
      else if (distance < -period / 2) distance += period;
      const steps = Math.ceil(Math.abs(distance) / 256);
      wheel.goal = value;
      wheel.from = wheel.shown;
      wheel.to = wheel.from + distance;
      wheel.start = now;
      wheel.duration = steps ? 160 + 43 * steps : 0;
    }
    if (wheel.duration) {
      const t = eased(now - wheel.start, wheel.duration);
      wheel.shown = wrap(wheel.from + Math.trunc((wheel.to - wheel.from) * t / 256));
      if (t === 256) wheel.duration = 0;
    }
  }

  function classicOrbit(age) {
    if (age < idleScrollPeriod) return [0, classicHeaderY];
    const phase = age % idleScrollPeriod;
    const lanes = classicFooterY - classicHeaderY;
    let left = 0, down = lanes;
    if (phase < orbitLegMs) {
      down = 0;
      left = eased(phase, orbitLegMs) * orbitTravel >> 8;
    } else if (phase < 2 * orbitLegMs) {
      down = eased(phase - orbitLegMs, orbitLegMs) * lanes >> 8;
      left = orbitTravel;
    } else if (phase < 3 * orbitLegMs) {
      left = orbitTravel - (eased(phase - 2 * orbitLegMs, orbitLegMs) * orbitTravel >> 8);
    }
    return Math.floor(age / idleScrollPeriod) % 2 ?
      [-left, classicHeaderY + down] : [left, classicFooterY - down];
  }

  function alarmRetreat(age, rows) {
    if (age < idleScrollPeriod) return 0;
    const phase = age % idleScrollPeriod;
    if (phase < alarmWipeMs) return Math.floor(phase * rows / alarmWipeMs);
    if (phase < alarmWipeReturnMs) return rows;
    return Math.floor(Math.max(0, alarmWipeReturnMs + alarmWipeMs - phase) * rows / alarmWipeMs);
  }

  function scrollBody(frame, preserveSeconds, age, forecast) {
    if (age < idleScrollPeriod) return;
    const phase = age % idleScrollPeriod;
    const half = idleScrollPeriod / 2;
    if (phase >= half + idleScrollStep) return;
    const shift = phase >= idleScrollStep && phase < half ? 2 : 1;
    const width = 128 - shift;
    for (let p = 0; p < (forecast ? 2 : 8); p++) {
      const keep = p === 6 && preserveSeconds ? 6 : 0;
      const start = p * 128;
      for (let x = 0; x < width; x++) {
        const index = start + x;
        frame[index] = (frame[index + shift] & ~keep) | (frame[index] & keep);
      }
      for (let x = width; x < 128; x++) frame[start + x] &= keep;
    }
  }

  class Renderer {
    draw(face, value, now, animate = true, direction = 1) {
      if (face !== 1 && face !== 2 && face !== 3) face = 0;
      const dial = face === 0 && (value.dial === 1 || value.dial === 2) ? value.dial : 0;
      const font = globalThis.ClockLinkFonts?.[value.font ?? globalThis.ClockLinkDefaultFont]
        ?? {digits: ClockLinkArt.digits, cjk: 1};
      const forecast = face === 1 && value.weather?.days?.length === 7 && (value.forecastDay ?? 0) < 7;
      const page = value.courseRing ? ringPage : face === 3 ? todayPage : dial ? dial + 3 : face === 1 && !forecast ? 3 : face;
      const today = page === todayPage ? (value.todayFrames ?? []) : [];
      let dayChanged = false;
      if (page === todayPage) {
        if (this.page !== todayPage) this.todayAt = now;
        const period = value.autoSeconds ? value.autoSeconds * 1000 : 6000;
        const index = today.length ? Math.floor((now - this.todayAt) / period) % today.length : -1;
        value.todayBitmap = today[index];
        dayChanged = this.page === todayPage && this.todayIndex !== index;
        this.todayIndex = index;
      }
      let offset = 0, scrolling = false;
      if (page !== ringPage && (forecast || face === 2)) {
        const index = forecast ? clip(value.forecastDay ?? 0, 0, 6) :
          clip(value.selected ?? 0, 0, Math.max(0, (value.alarms?.length ?? 0) - 1));
        let goal = index * cardHeight;
        if (!animate || this.cards?.page !== page) {
          this.cards = {page, index, goal, from: goal, shown: goal, start: now - cardSlideMs};
        } else if (this.cards.index !== index) {
          this.cards.index = index;
          this.cards.from = this.cards.shown;
          if (forecast) {
            const distance = goal - this.cards.from;
            if (distance > forecastCycle / 2) goal -= forecastCycle;
            else if (distance < -forecastCycle / 2) goal += forecastCycle;
          }
          this.cards.goal = goal;
          this.cards.start = now;
        }
        const t = eased(now - this.cards.start, cardSlideMs);
        offset = (this.cards.from * (256 - t) + this.cards.goal * t + 128) >> 8;
        if (offset < 0) offset += forecastCycle;
        else if (offset >= forecastCycle) offset -= forecastCycle;
        this.cards.shown = offset;
        scrolling = t < 256;
      } else this.cards = null;
      const guarded = value.screenProtection || value.idleScroll >= 3;
      const phase = guarded ? Math.floor(now / 2000) & 3 : -1;
      const swapped = Boolean(guarded && page !== ringPage && face > 0 && (Math.floor(now / 12000) & 1));
      const pose = poses[page].slice();
      if (swapped) pose[0] = face === 2 ? 55 : 3;
      const headerMove = this.page === page && swapped !== this.swapped;
      const pageChanged = this.page !== page || dayChanged || headerMove;
      if (pageChanged && this.page !== undefined && animate) {
        const enteringOrLeavingRing = page === ringPage || this.page === ringPage;
        this.move = {start: now, from: this.pose, body: this.body,
                     direction: headerMove ? (pose[0] > this.pose[0] ? 1 : -1) :
                       enteringOrLeavingRing || dayChanged ? 1 : direction,
                     horizontal: this.page === page || (mainPage(this.page) && mainPage(page)),
                     headerMove};
      }
      this.page = page;
      this.swapped = swapped;
      const idleScroll = animate && value.autoSeconds === 0 ? value.idleScroll : 0;
      const moving = !!this.move;
      if (!idleScroll || pageChanged || moving || (scrolling && !forecast) || this.stillAt === undefined ||
          this.stillFont !== value.font || this.stillFormat !== value.format ||
          this.stillEnglish !== value.english) this.stillAt = now;
      this.stillFont = value.font;
      this.stillFormat = value.format;
      this.stillEnglish = value.english;
      const idleAge = idleScroll ? now - this.stillAt : 0;
      const target = body(face, value, font, offset, idleScroll >= 2 ? idleAge : 0, dial, phase, swapped);
      let backdrop = target;
      if (this.move && (!animate || now - this.move.start >= switchMs)) this.move = null;
      if (this.move) {
        const t = transition(this.move.body, target, now - this.move.start, this.move.direction, this.move.horizontal);
        if (this.move.headerMove) backdrop.fill(0, 0, 256);
        this.pose = pose.map((pos, i) => (this.move.from[i] * (256 - t) + pos * t + 128) >> 8);
      } else this.pose = pose;
      if (page !== todayPage && ((idleScroll === 2 && page !== 0) || (idleScroll === 1 && !forecast)))
        scrollBody(backdrop, idleScroll === 1 && face === 0, idleAge, forecast);
      this.body = backdrop;

      const digits = value.valid ? [...(pad(value.hour) + pad(value.minute) + pad(value.second))].map(Number) : Array(6).fill(10);
      if (!this.digits) this.digits = digits.map(goal => ({goal, shown: goal * 256, duration: 0}));
      const second = value.valid ? ((value.hour24 ?? value.hour) * 60 + value.minute) * 60 + value.second : null;
      const delta = second !== null && this.second != null ? (second + 86400 - this.second) % 86400 : 0;
      const clockDirection = delta > 0 && delta < 60 ? 1 : 0;
      this.second = second;
      const [x, y, w, h] = this.pose;
      const frame = backdrop.slice();
      rect(frame, x, y, w, h, 0);
      const fontWidth = Math.min(Math.floor((h * 4 + 3) / 7), Math.floor(16 * w / 120));
      let rolling = false;
      for (let i = 0; i < 6; i++) {
        const l = Math.round(left[i] * w / 120);
        const r = Math.round((left[i] + widths[i]) * w / 120);
        const wheel = this.digits[i];
        advanceWheel(wheel, digits[i], now, clockDirection, animate);
        rolling = rolling || wheel.duration !== 0;
        drawWheel(frame, x + l, y, r - l, h, fontWidth, wheel, font);
      }
      const breathing = animate && page === 0 && !this.move;
      const level = breathing ? breathingColon(now) : colonFull;
      if (level) {
        const dot = w >= 95 ? 3 : 2;
        for (const column of [38, 81]) {
          const cx = x + Math.round(column * w / 120);
          if (!nativeColon(frame, cx + (dot >> 1), y, fontWidth, h, font, level)) {
            clockDot(frame, cx, y + Math.floor(h / 3) - (dot >> 1), dot, level);
            clockDot(frame, cx, y + Math.floor(2 * h / 3) - (dot >> 1), dot, level);
          }
        }
      }
      return {frame, rect: this.pose.slice(), active: Boolean(this.move || rolling || breathing || scrolling ||
        (page !== todayPage && idleScroll) || today.length > 1)};
    }
  }

  function present(canvas, frame) {
    const ctx = canvas.getContext("2d");
    const image = ctx.createImageData(128, 64);
    const data = image.data;
    for (let y = 0; y < 64; y++) {
      const page = (y >> 3) * 128, bit = 1 << (y & 7);
      for (let x = 0; x < 128; x++) {
        const lit = frame[page + x] & bit;
        const i = (y * 128 + x) * 4;
        data[i] = lit ? 157 : 5; data[i+1] = lit ? 245 : 13; data[i+2] = lit ? 221 : 18; data[i+3] = 255;
      }
    }
    ctx.putImageData(image, 0, 0);
  }

  globalThis.ClockLinkOled = {Renderer, present};
})();
