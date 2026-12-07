use super::*;
use eframe::App as _;

struct TestPanel {
    panel: Panel,
    ctx: egui::Context,
    frame: eframe::Frame,
}

impl TestPanel {
    fn draw(&mut self, events: Vec<egui::Event>, focused: bool) -> egui::FullOutput {
        let input = egui::RawInput {
            events,
            focused,
            screen_rect: Some(egui::Rect::from_min_size(
                egui::Pos2::ZERO,
                Vec2::new(985.0, 680.0),
            )),
            ..Default::default()
        };
        self.ctx
            .run(input, |ctx| self.panel.update(ctx, &mut self.frame))
    }

    fn wait_for(&mut self, condition: impl Fn(&Snapshot) -> bool) -> Snapshot {
        let deadline = Instant::now() + Duration::from_secs(28);
        while Instant::now() < deadline {
            let _ = self.draw(Vec::new(), true);
            assert!(self.panel.error.is_none(), "{:?}", self.panel.error);
            if let Some(snapshot) = self.panel.snapshot.as_deref().filter(|s| condition(s)) {
                return snapshot.clone();
            }
            std::thread::sleep(Duration::from_millis(12));
        }
        panic!("Keil did not reach the expected button state");
    }

    fn advance(&mut self, ms: u32) -> Snapshot {
        let tick = self.panel.snapshot.as_ref().unwrap().tick_ms;
        self.wait_for(|s| s.tick_ms.wrapping_sub(tick) >= ms)
    }

    fn key(&mut self, key: egui::Key, pressed: bool) {
        let _ = self.draw(
            vec![egui::Event::Key {
                key,
                physical_key: Some(key),
                pressed,
                repeat: false,
                modifiers: egui::Modifiers::NONE,
            }],
            true,
        );
    }

    fn tap(&mut self, key: egui::Key) -> Snapshot {
        let bit = 1u8
            << NUMBER_KEYS
                .iter()
                .position(|number| *number == key)
                .unwrap();
        self.key(key, true);
        self.wait_for(|s| s.buttons & bit != 0);
        self.advance(75);
        self.key(key, false);
        self.wait_for(|s| s.buttons & bit == 0);
        self.advance(75)
    }

    fn mouse(&mut self, pos: egui::Pos2, pressed: bool) {
        let _ = self.draw(
            vec![
                egui::Event::PointerMoved(pos),
                egui::Event::PointerButton {
                    pos,
                    button: egui::PointerButton::Primary,
                    pressed,
                    modifiers: egui::Modifiers::NONE,
                },
            ],
            true,
        );
    }
}

fn button_center(output: &egui::FullOutput, label: &str) -> egui::Pos2 {
    output
        .shapes
        .iter()
        .find_map(|clipped| match &clipped.shape {
            egui::Shape::Text(text) if text.galley.text() == label => {
                Some(text.pos + text.galley.size() * 0.5)
            }
            _ => None,
        })
        .unwrap_or_else(|| panic!("Could not locate {label}"))
}

#[test]
#[ignore = "requires a Windows installation of Keil µVision and the interactive AXF"]
fn keil_button_hold_and_chord() {
    let project = match std::env::var_os("CLOCKLINK_TEST_PROJECT") {
        Some(path) => PathBuf::from(path),
        None => PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../..")
            .join(PROJECT),
    };
    let ctx = egui::Context::default();
    let mut panel = Panel {
        path: default_keil().unwrap().to_string_lossy().into_owned(),
        project: Some(project),
        requests: None,
        events: None,
        worker: None,
        snapshot: None,
        pixels: None,
        video: VecDeque::new(),
        keyboard_buttons: 0,
        pointer_button: 0,
        buttons: 0,
        connection: None,
        error: None,
        time: "07:29:58".into(),
    };
    panel.connect(&ctx);
    let mut app = TestPanel {
        panel,
        ctx,
        frame: eframe::Frame::_new_kittest(),
    };
    app.wait_for(|s| s.mode == 0 && s.aperture[2] > 0);
    let keys = app.draw(Vec::new(), true);
    let k1 = button_center(&keys, "K1 调时");
    let k6 = button_center(&keys, "K6 帮助");

    app.mouse(k1, true);
    assert_eq!(app.panel.buttons, 1);
    assert_eq!(app.advance(140).mode, 0);
    app.mouse(k1, false);
    let hour = app.wait_for(|s| s.mode == 1).draft_hour;

    app.mouse(k1, true);
    app.key(egui::Key::Num3, true);
    assert_eq!(app.panel.buttons, 0b000101);
    let draft = (hour + 1) % 24;
    app.wait_for(|s| s.mode == 1 && s.draft_hour == draft);
    assert_eq!(app.advance(185).draft_hour, draft);
    app.key(egui::Key::Num3, false);
    app.mouse(k1, false);
    app.wait_for(|s| s.mode == 2);

    app.key(egui::Key::Num1, true);
    assert_eq!(app.advance(120).mode, 2);
    app.key(egui::Key::Num1, false);
    let initial = app.wait_for(|s| s.mode == 6).draft_second;
    let keys = app.draw(Vec::new(), true);
    let add = button_center(&keys, "K3 ＋");
    app.mouse(add, true);
    app.wait_for(|s| s.draft_second == (initial + 1) % 60);
    let added = app.advance(680).draft_second;
    assert!((60 + added - initial) % 60 >= 3);
    app.mouse(add, false);
    let stopped = app.wait_for(|s| s.buttons & 4 == 0).draft_second;
    assert_eq!(app.advance(540).draft_second, stopped);

    app.key(egui::Key::Num4, true);
    app.wait_for(|s| s.draft_second == (stopped + 59) % 60);
    let reduced = app.advance(670).draft_second;
    assert!((60 + stopped - reduced) % 60 >= 3);
    app.key(egui::Key::Num4, false);
    let draft_second = app.wait_for(|s| s.buttons & 8 == 0).draft_second;
    let saved = app.tap(egui::Key::Num1);
    assert!(saved.manual && saved.mode == 0);
    assert_eq!(saved.second, draft_second);

    app.mouse(k1, true);
    let away = k1 + Vec2::new(50.0, -60.0);
    let _ = app.draw(vec![egui::Event::PointerMoved(away)], true);
    assert!(app.advance(450).manual);
    app.wait_for(|s| s.mode == 0 && !s.manual);
    assert_eq!(app.panel.buttons, 1);
    app.mouse(away, false);
    assert_eq!(app.advance(120).mode, 0);

    app.mouse(k6, true);
    let second = app.wait_for(|s| s.help).second;
    app.wait_for(|s| s.help && s.second != second);
    app.key(egui::Key::Num2, true);
    app.wait_for(|s| s.help && s.face == 1);
    app.key(egui::Key::Num2, false);
    app.mouse(k6, false);
    app.wait_for(|s| !s.help && s.face == 1 && s.aperture == [55, 2, 70, 14]);

    app.key(egui::Key::Num6, true);
    app.wait_for(|s| s.help);
    let _ = app.draw(vec![egui::Event::WindowFocused(false)], false);
    assert_eq!(app.panel.buttons, 0);
    app.wait_for(|s| !s.help && s.face == 1);

    assert_eq!(app.tap(egui::Key::Num2).face, 2);
    app.key(egui::Key::Num3, true);
    let selected = app.wait_for(|s| s.selected == 1).selected;
    assert_eq!(
        app.advance(720).selected,
        selected,
        "the list moves once per press"
    );
    app.key(egui::Key::Num3, false);
    let keys = app.draw(Vec::new(), true);
    let set_alarm = button_center(&keys, "K1 设铃");
    app.mouse(set_alarm, true);
    app.advance(105);
    app.mouse(set_alarm, false);
    app.wait_for(|s| s.mode == 3 && s.selected == selected);
    let alarm_hour = app.tap(egui::Key::Num3).draft_hour;
    assert_eq!(app.tap(egui::Key::Num1).mode, 4);
    app.key(egui::Key::Num4, true);
    app.wait_for(|s| s.draft_minute == 59);
    assert!(app.advance(650).draft_minute < 59);
    app.key(egui::Key::Num4, false);
    let alarm_minute = app.wait_for(|s| s.buttons & 8 == 0).draft_minute;
    let keys = app.draw(Vec::new(), true);
    let save_alarm = button_center(&keys, "K1 保存");
    app.mouse(save_alarm, true);
    app.advance(105);
    app.mouse(save_alarm, false);
    let saved = |s: &Snapshot| {
        let alarm = s.alarms[usize::from(selected)];
        s.mode == 0 && alarm.enabled && alarm.hour == alarm_hour && alarm.minute == alarm_minute
    };
    app.wait_for(|s| saved(s) && s.storage == 1);
    let controls = app.draw(Vec::new(), true);
    let select_font = button_center(&controls, FONT_NAMES[DEFAULT_FONT]);
    app.mouse(select_font, true);
    app.advance(100);
    app.mouse(select_font, false);
    let menu = app.draw(Vec::new(), true);
    let sans = button_center(&menu, FONT_NAMES[7]);
    app.mouse(sans, true);
    app.advance(100);
    app.mouse(sans, false);
    app.wait_for(|s| saved(s) && s.font == 7 && s.storage == 1);
    app.panel.push(Action::Reboot);
    app.wait_for(|s| s.face == 0 && saved(s) && s.font == 7);
}
