import {
  ButtonItem,
  ConfirmModal,
  DialogButton,
  DropdownItem,
  Field,
  Focusable,
  PanelSection,
  PanelSectionRow,
  ModalRoot,
  ProgressBarWithInfo,
  SliderField,
  ToggleField,
  showModal,
  staticClasses,
} from "@decky/ui";
import { callable, definePlugin, toaster } from "@decky/api";
import { CSSProperties, ReactElement, useCallback, useEffect, useRef, useState } from "react";
import { FaGamepad, FaLightbulb } from "react-icons/fa";
import { LuGamepad2 } from "react-icons/lu";
import { TbAdjustmentsHorizontal } from "react-icons/tb";

type Feature = "vibration" | "macros" | "lights" | "firmware" | "button_swap" | "calibration" | "g7_leds";

type State = {
  connected: boolean;
  error?: string;
  unsupported?: string;
  model?: string;
  pid?: string;
  features?: Feature[];
  firmware?: string;
  gcm?: string;
  vibration?: number;
  quick_trigger_left?: boolean;
  quick_trigger_right?: boolean;
  left_trigger_start?: number;
  left_trigger_end?: number;
  right_trigger_start?: number;
  right_trigger_end?: number;
  left_stick_inner?: number;
  left_stick_outer?: number;
  right_stick_inner?: number;
  right_stick_outer?: number;
  dpad_diagonal_lock?: boolean;
  left_stick_dpad_swap?: boolean;
  layout_swapped?: boolean;
  led_legion?: number;
  led_m?: number;
};

const getState = callable<[], State>("get_state");
const setSetting = callable<[key: string, value: number], State>("set_setting");
const factoryDefaults = callable<[], State>("factory_defaults");

type Lights = {
  mode: "untouched" | "off" | "static" | "breathing" | "rainbow" | "ambilight";
  color: [number, number, number];
  brightness: number;
  speed: number;
  per_led: boolean;
  vividness: number;
  smoothing: number;
  fps: number;
  legion: "follow" | "color" | "off";
  legion_color: [number, number, number];
  legion_brightness: number;
  ambilight_status?: string;
  error?: string | null;
  paused?: boolean;
  firmware?: FwKind;
};

// "patched" (paddles + per-LED), "stock", or null when it cannot be told: then every option shows.
type FwKind = "patched" | "stock" | null;
let fwKindCache: Promise<FwKind> | null = null;

function fetchFirmwareKind(): Promise<FwKind> {
  fwKindCache ??= getFirmware()
    .then((f): FwKind => (f.mode === "running" && f.patched !== null ? (f.patched ? "patched" : "stock") : null))
    .catch(() => {
      fwKindCache = null;
      return null;
    });
  return fwKindCache;
}

function forgetFirmwareKind() {
  fwKindCache = null;
}

function useFirmwareKind(): FwKind | undefined {
  const [kind, setKind] = useState<FwKind | undefined>(undefined);
  useEffect(() => {
    fetchFirmwareKind().then(setKind);
  }, []);
  return kind;
}

const getButtonSwap = callable<[], { swapped: boolean; error: string | null }>("get_button_swap");
const setButtonSwap = callable<[on: boolean], { swapped: boolean; error: string | null }>("set_button_swap");

function ButtonSwapToggle() {
  const [swapped, setSwapped] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const stock = useFirmwareKind() === "stock";
  useEffect(() => {
    getButtonSwap().then((r) => setSwapped(r.swapped));
  }, []);
  // With the stock firmware M is not a button of its own: the swap has nothing to swap. Still shown
  // when it is on, so it can be turned off.
  if (swapped === null || (stock && !swapped)) return null;
  return (
    <PanelSectionRow>
      <ToggleField
        label="Swap Legion and M"
        description={
          stock
            ? "Needs the patched firmware (General tab): with the stock firmware M is not a button of its own, so this has no effect."
            : "Legion opens the Quick Access menu, M is the Steam button. The controller reconnects for a moment."
        }
        checked={swapped}
        disabled={busy}
        onChange={async (on: boolean) => {
          setBusy(true);
          setSwapped(on);
          const r = await setButtonSwap(on);
          setSwapped(r.swapped);
          setBusy(false);
          if (r.error) toaster.toast({ title: "UltraDeck G9", body: r.error });
        }}
      />
    </PanelSectionRow>
  );
}

type MacroStep = { pause: number; key: number; hold: number };
type Macro = { hold: boolean; loop: boolean; loop_pause: number; events: MacroStep[]; unreadable?: boolean };
type Paddle = { paddle: number; target: number };
type Paddles = {
  connected: boolean;
  error?: string;
  paddles?: Record<string, Paddle>;
  targets?: { code: number; name: string }[];
};

const getPaddles = callable<[], Paddles>("get_paddles");
const setPaddle = callable<[paddle: number, target: number], Paddles>("set_paddle");
const getMacro = callable<[paddle: number, force: boolean], { connected: boolean; error?: string; macro?: Macro; unreadable?: boolean }>("get_macro");
const removeMacroStep = callable<[paddle: number, index: number], Paddles>("remove_macro_step");
const setMacroOptions = callable<[paddle: number, hold: boolean, loop: boolean], Paddles>("set_macro_options");

const PADDLE_NAMES: Record<string, string> = {
  L4: "Left Top Paddle (L4)",
  R4: "Right Top Paddle (R4)",
  L5: "Left Bottom Paddle (L5)",
  R5: "Right Bottom Paddle (R5)",
};
const UNMAPPED = 0;
const MACRO_MAX_STEPS = 12; // the controller keeps at most 12 steps per macro (the Legion app's limit)
const MACRO = 0xff;

const BUTTON_LIKE: CSSProperties = {
  padding: "12px 24px",
  borderRadius: 4,
  background: "#3d4450",
  color: "#fff",
  fontSize: 16,
  textAlign: "center",
  cursor: "pointer",
};

// Recording on the controller itself (stock firmware: M + paddle). Pressing the controller's buttons
// must not act on this window, so nothing in it can take the gamepad focus and B does not close it:
// Done and Cancel are touch only.
function RecordModal({ closeModal, name, onDone }: { closeModal?: () => void; name: string; onDone: () => void }) {
  return (
    <ModalRoot bAllowFullSize bHideCloseIcon bDisableBackgroundDismiss onCancel={() => undefined} onEscKeypress={() => undefined}>
      <div style={{ padding: "8px 4px", display: "flex", flexDirection: "column", gap: 18, minHeight: "50vh" }}>
        <div style={{ fontSize: 24, fontWeight: "bold" }}>Recording a macro on {name}</div>
        <ol style={{ fontSize: 18, lineHeight: 1.7, margin: 0, paddingLeft: 24 }}>
          <li>On the controller, press M + {name}.</li>
          <li>Press the buttons of the macro, with the pauses you want between them.</li>
          <li>Press {name} again to stop, then tap Done.</li>
        </ol>
        <div style={{ fontSize: 14, opacity: 0.75 }}>
          Up to {MACRO_MAX_STEPS} steps: past that the controller vibrates and stops recording. Each small stick movement
          is a step, so a flick can take three or more and a rotation fills the macro. Extra steps can be removed
          afterwards. The controller does not act on this window while it is open: use the touch screen.
        </div>
        <div style={{ marginTop: "auto", display: "flex", gap: 12 }}>
          <div style={{ ...BUTTON_LIKE, flex: 1, background: "#1a9fff" }} onClick={() => { closeModal?.(); onDone(); }}>
            Done
          </div>
          <div style={{ ...BUTTON_LIKE, flex: 1 }} onClick={() => closeModal?.()}>
            Cancel
          </div>
        </div>
      </div>
    </ModalRoot>
  );
}

function MacroModal({ closeModal, name, paddle, targets, onChanged }: {
  closeModal?: () => void;
  name: string;
  paddle: number;
  targets: { code: number; name: string }[];
  onChanged: () => void;
}) {
  const [macro, setMacro] = useState<Macro | null | undefined>(undefined);
  const [error, setError] = useState<string | undefined>();
  const [busy, setBusy] = useState(false);
  const keyName = (code: number) => targets.find((t) => t.code === code)?.name ?? `Key ${code}`;

  const UNREADABLE: Macro = { hold: false, loop: false, loop_pause: 0, events: [], unreadable: true };
  // The steps are asked for only when the paddle is set to a macro, and only here: a macro recorded
  // past the step limit makes the controller restart when they are read.
  // force: read even a macro that made the controller restart before (after a new recording, or when
  // the user asks to try again).
  const read = async (force = false) => {
    const r = await getPaddles();
    onChanged();
    const p = r.paddles && Object.values(r.paddles).find((x) => x.paddle === paddle);
    if (!p) {
      setError(r.error ?? "Controller not found");
      return;
    }
    setError(undefined);
    if (p.target !== MACRO) {
      setMacro(null);
      return;
    }
    const m = await getMacro(paddle, force);
    if (m.error) setError(m.error);
    setMacro(m.macro ? (m.macro.events.length ? m.macro : null) : m.unreadable ? UNREADABLE : undefined);
  };
  useEffect(() => {
    read();
  }, []);

  const options = async (hold: boolean, loop: boolean) => {
    setBusy(true);
    const r = await setMacroOptions(paddle, hold, loop);
    if (r.error) setError(r.error);
    await read();
    setBusy(false);
  };

  const secs = (ms: number) => `${(ms / 1000).toFixed(ms < 1000 ? 2 : 1)} s`;
  return (
    <ModalRoot bAllowFullSize onCancel={() => closeModal?.()} onEscKeypress={() => closeModal?.()}>
      <div style={{ padding: "8px 4px", display: "flex", flexDirection: "column", gap: 14 }}>
        <div style={{ fontSize: 24, fontWeight: "bold" }}>Macro on {name}</div>
        {error && <div style={{ color: "#ff7b6b" }}>{error}</div>}
        {macro === undefined ? (
          error ? null : <div>Reading the controller…</div>
        ) : macro === null ? (
          <div style={{ opacity: 0.8 }}>No macro on this paddle. Record one on the controller.</div>
        ) : macro.unreadable ? (
          <div style={{ color: "#ffb84d" }}>
            The controller did not give back the steps of this macro, so they are not asked for again on their own. The
            macro still works on the paddle. Read it again, record it again, or delete it.
          </div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 2, maxHeight: "40vh", overflowY: "auto" }}>
            {macro.events.map((e, i) => (
              <div key={i}>
                {i > 0 && <div style={{ fontSize: 13, opacity: 0.6, paddingLeft: 28 }}>wait {secs(e.pause)}</div>}
                <Focusable
                  style={{ display: "flex", gap: 12, fontSize: 16, alignItems: "center" }}
                  flow-children="row"
                >
                  <span style={{ width: 16, opacity: 0.6 }}>{i + 1}</span>
                  <span style={{ flex: 1 }}>{keyName(e.key)}</span>
                  <span style={{ opacity: 0.7 }}>held {secs(e.hold)}</span>
                  <DialogButton
                    style={{ width: 40, minWidth: 40, height: 28, padding: 0 }}
                    disabled={busy}
                    onClick={async () => {
                      setBusy(true);
                      const r = await removeMacroStep(paddle, i);
                      if (r.error) setError(r.error);
                      await read();
                      setBusy(false);
                    }}
                  >
                    ✕
                  </DialogButton>
                </Focusable>
              </div>
            ))}
          </div>
        )}
        {macro && !macro.unreadable && (
          <>
            <ToggleField
              label="Hold"
              description="The macro runs while the paddle is held."
              checked={macro.hold}
              disabled={busy}
              onChange={(v: boolean) => options(v, macro.loop)}
            />
            <ToggleField
              label="Loop"
              description="The macro repeats."
              checked={macro.loop}
              disabled={busy}
              onChange={(v: boolean) => options(macro.hold, v)}
            />
          </>
        )}
        <Focusable style={{ display: "flex", gap: 12, marginTop: 8 }} flow-children="row">
          {(error || macro?.unreadable) && (
            <DialogButton
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                setMacro(undefined);
                setError(undefined);
                await read(true);
                setBusy(false);
              }}
            >
              Read Again
            </DialogButton>
          )}
          <DialogButton disabled={busy} onClick={() => showModal(<RecordModal name={name} onDone={() => read(true)} />)}>
            {macro ? "Record Again" : "Record"}
          </DialogButton>
          {macro && (
            <DialogButton
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                const r = await setPaddle(paddle, UNMAPPED);
                setBusy(false);
                onChanged();
                if (r.error) setError(r.error);
                else closeModal?.();
              }}
            >
              Delete
            </DialogButton>
          )}
        </Focusable>
      </div>
    </ModalRoot>
  );
}

function PaddlesSection({ macros, firmware }: { macros: boolean; firmware: boolean }) {
  const detected = useFirmwareKind();
  // A pad without our firmware (G7) always behaves as on the stock one.
  const kind = firmware ? detected : "stock";
  const [state, setState] = useState<Paddles | null>(null);
  const [busy, setBusy] = useState(false);

  const apply = (next: Paddles) => {
    if (next.error) toaster.toast({ title: "UltraDeck G9", body: next.error });
    setState((s) => (next.connected ? next : s && next.error ? { ...s, error: next.error } : next));
  };

  useEffect(() => {
    getPaddles().then(apply);
  }, []);

  if (!state) return <PanelSection><PanelSectionRow>Reading the paddles…</PanelSectionRow></PanelSection>;
  if (!state.paddles || !state.targets) {
    return (
      <PanelSection>
        <PanelSectionRow>Paddles: {state.error ?? "controller not found"}</PanelSectionRow>
      </PanelSection>
    );
  }
  const keys = state.targets.map((t) => ({ data: t.code, label: t.name }));

  const options = [{ data: UNMAPPED, label: "Nothing (Own Button)" }, ...keys];
  // Stock firmware: "Macro…" opens the macro window (steps, recording on the controller, Hold, Loop).
  // Patched firmware: M no longer records, so a macro left from before only shows, to be replaced.
  const withMacro = [...options, { data: MACRO, label: kind === "patched" ? "Macro (Legion App)" : "Macro…" }];
  const reload = () => getPaddles().then(apply);
  const entries = Object.entries(state.paddles);
  // With the patched firmware the paddles are buttons of their own: the remap is only shown for a
  // paddle that still has one, so it can be put back to Nothing.
  const shown = kind === "patched" ? entries.filter(([, p]) => p.target !== UNMAPPED) : entries;
  if (!shown.length) return null;

  return (
    <PanelSection title="Back Paddles">
      <PanelSectionRow>
        {kind === "stock"
          ? "Each paddle can act as another button of the controller."
          : kind === "patched"
            ? "Patched firmware: set the paddles in Steam's controller settings and put these back on Nothing."
            : "For the stock firmware. With the patched one, set the paddles in Steam's controller settings and leave these on Nothing."}
      </PanelSectionRow>
      {shown.map(([name, p]) => (
        <div key={name}>
          <PanelSectionRow>
            <DropdownItem
              label={PADDLE_NAMES[name] ?? name}
              rgOptions={macros && (kind !== "patched" || p.target === MACRO) ? withMacro : options}
              selectedOption={p.target}
              disabled={busy}
              onChange={async (o: { data: number }) => {
                if (o.data === MACRO && kind !== "patched") {
                  showModal(
                    <MacroModal name={name} paddle={p.paddle} targets={state.targets!} onChanged={reload} />,
                  );
                  return;
                }
                if (o.data === p.target) return;
                setBusy(true);
                apply(await setPaddle(p.paddle, o.data));
                setBusy(false);
              }}
            />
          </PanelSectionRow>
        </div>
      ))}
    </PanelSection>
  );
}

const getLights = callable<[], Lights>("get_lights");
const setLights = callable<[changes: Partial<Lights>], Lights>("set_lights");
const prepareSuspend = callable<[], void>("prepare_suspend");
const resumeLights = callable<[], void>("resume");

declare const SteamClient: any;

const QUICK_TRIGGER = "A light press counts as fully pressed. Needs the trigger switch on long travel.";
const VIBRATION_LABELS = ["Off", "25%", "50%", "75%", "100%"];
const WRITE_DELAY_MS = 500; // sliders write once they stop moving: the pad stores every write in flash
const VIBRATION_DELAY_MS = 150; // five notches: short wait, so the buzz follows the slider

const LIGHT_MODES: { data: Lights["mode"]; label: string }[] = [
  { data: "untouched", label: "Not Controlled" },
  { data: "ambilight", label: "Ambilight" },
  { data: "static", label: "Static" },
  { data: "breathing", label: "Breathing" },
  { data: "rainbow", label: "Rainbow" },
  { data: "off", label: "Off" },
];

const AMBILIGHT_STATUS: Record<string, string> = {
  running: "Following the screen",
  no_source: "Waiting for a game picture",
  shared: "Paused while another app captures the screen",
  unavailable: "Screen capture not available on this system",
  idle: "Starting…",
};

function hsvToRgb(h: number, s: number): [number, number, number] {
  const f = (n: number) => {
    const k = (n + h / 60) % 6;
    return Math.round(255 * (1 - (s / 100) * Math.max(0, Math.min(k, 4 - k, 1))));
  };
  return [f(5), f(3), f(1)];
}

function rgbToHs([r, g, b]: [number, number, number]): [number, number] {
  const max = Math.max(r, g, b);
  const d = max - Math.min(r, g, b);
  if (max === 0 || d === 0) return [0, 0];
  let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  h = Math.round(h * 60);
  return [(h + 360) % 360, Math.round((d / max) * 100)];
}

// Left/right on a slider, through Steam's own navigation hooks (onMoveLeft/onMoveRight, as the tab
// header uses): Steam asks the slider before it moves the focus sideways, and up/down and B stay
// entirely Steam's. Reading the raw direction events instead left the focus stuck on the slider.
// Presses that follow each other quickly (the stick or D-pad held) count as fast.
function useSideMoves(step: (dir: -1 | 1, fast: boolean) => void): any {
  const last = useRef(0);
  const move = (dir: -1 | 1) => {
    const now = Date.now();
    step(dir, now - last.current < 250);
    last.current = now;
    return true;
  };
  return { onMoveLeft: () => move(-1), onMoveRight: () => move(1) };
}

type RangeProps = {
  label: string;
  low: number;
  high: number;
  onChange: (low: number, high: number, moved: "low" | "high") => void;
};

// One bar with two handles. Controller: left/right moves the highlighted handle, A switches handle.
// Touch: drag the handle nearest to the finger.
function RangeSlider({ label, low, high, onChange }: RangeProps) {
  const [active, setActive] = useState<"low" | "high">("low");
  const [focused, setFocused] = useState(false);
  const track = useRef<HTMLDivElement>(null);
  const dragging = useRef<"low" | "high" | null>(null);
  const sideMoves = useSideMoves((dir, fast) => move(active, (active === "low" ? low : high) + dir * (fast ? 2 : 1)));

  const move = (which: "low" | "high", v: number) => {
    v = Math.round(v);
    if (which === "low") {
      v = Math.max(0, Math.min(v, high - 1));
      if (v !== low) onChange(v, high, "low");
    } else {
      v = Math.min(100, Math.max(v, low + 1));
      if (v !== high) onChange(low, v, "high");
    }
  };

  const valueAt = (clientX: number) => {
    const r = track.current!.getBoundingClientRect();
    return ((clientX - r.left) / r.width) * 100;
  };

  const thumb = (which: "low" | "high", v: number) => {
    const on = focused && active === which;
    return (
      <div
        style={{
          position: "absolute",
          left: `${v}%`,
          top: "50%",
          width: on ? 20 : 16,
          height: on ? 20 : 16,
          transform: "translate(-50%, -50%)",
          borderRadius: "50%",
          background: on ? "#fff" : "#c7d5e0",
          boxShadow: on ? "0 0 0 3px #1a9fff" : "0 1px 3px rgba(0,0,0,.6)",
        }}
      />
    );
  };

  return (
    <Field
      label={label}
      description={
        <div style={{ display: "flex", justifyContent: "space-between" }}>
          <span style={{ color: focused && active === "low" ? "#fff" : undefined }}>
            {low}%
          </span>
          <span style={{ color: focused && active === "high" ? "#fff" : undefined }}>
            {high}%
          </span>
        </div>
      }
      childrenLayout="below"
      bottomSeparator="none"
    >
      <Focusable
        noFocusRing
        onGamepadFocus={() => setFocused(true)}
        onGamepadBlur={() => setFocused(false)}
        onOKButton={() => setActive((a) => (a === "low" ? "high" : "low"))}
        onOKActionDescription="Switch Handle"
        {...sideMoves}
        style={{
          padding: "10px 10px",
          borderRadius: 4,
          background: focused ? "rgba(255,255,255,.08)" : undefined,
        }}
      >
        <div
          ref={track}
          style={{ position: "relative", height: 20, touchAction: "none" }}
          onPointerDown={(e) => {
            const v = valueAt(e.clientX);
            const which = Math.abs(v - low) <= Math.abs(v - high) ? "low" : "high";
            dragging.current = which;
            setActive(which);
            e.currentTarget.setPointerCapture(e.pointerId);
            move(which, v);
          }}
          onPointerMove={(e) => dragging.current && move(dragging.current, valueAt(e.clientX))}
          onPointerUp={() => (dragging.current = null)}
          onPointerCancel={() => (dragging.current = null)}
        >
          <div style={{ position: "absolute", left: 0, right: 0, top: 8, height: 4, borderRadius: 2, background: "#3d4450" }} />
          <div
            style={{
              position: "absolute",
              left: `${low}%`,
              width: `${high - low}%`,
              top: 8,
              height: 4,
              background: "#1a9fff",
            }}
          />
          {thumb("low", low)}
          {thumb("high", high)}
        </div>
      </Focusable>
    </Field>
  );
}

const HUE_GRADIENT = "linear-gradient(90deg, #f00, #ff0, #0f0, #0ff, #00f, #f0f, #f00)";
const rgbCss = (c: [number, number, number]) => `rgb(${c.join(",")})`;

type GradientProps = {
  label: string;
  value: number;
  min: number;
  max: number;
  background: string; // CSS background of the bar: it shows the colors the slider goes through
  showValue?: boolean;
  swatch?: string; // color shown next to the label
  onChange: (value: number) => void;
};

// A slider whose bar shows the colors it picks. Controller: left/right moves it (faster when held).
// Touch: drag along the bar.
function GradientSlider({ label, value, min, max, background, showValue, swatch, onChange }: GradientProps) {
  const [focused, setFocused] = useState(false);
  const track = useRef<HTMLDivElement>(null);
  const dragging = useRef(false);
  const pct = ((value - min) / (max - min)) * 100;
  const step = Math.max(1, Math.round((max - min) / 100));

  const set = (v: number) => {
    v = Math.max(min, Math.min(max, Math.round(v)));
    if (v !== value) onChange(v);
  };
  const sideMoves = useSideMoves((dir, fast) => set(value + dir * step * (fast ? 3 : 1)));
  const valueAt = (clientX: number) => {
    const r = track.current!.getBoundingClientRect();
    return min + ((clientX - r.left) / r.width) * (max - min);
  };

  return (
    <Field
      label={
        <div style={{ display: "flex", width: "100%", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
          <span>{label}</span>
          {swatch && <span style={{ width: 14, height: 14, borderRadius: "50%", background: swatch }} />}
          {showValue && <span style={{ opacity: 0.7 }}>{value}</span>}
        </div>
      }
      childrenLayout="below"
      bottomSeparator="none"
    >
      <Focusable
        noFocusRing
        onGamepadFocus={() => setFocused(true)}
        onGamepadBlur={() => setFocused(false)}
        // Steam only focuses a Focusable that has an A action: without one the pad skipped the bar.
        onOKButton={() => {}}
        {...sideMoves}
        style={{ padding: "10px 10px", borderRadius: 4, background: focused ? "rgba(255,255,255,.08)" : undefined }}
      >
        <div
          ref={track}
          style={{ position: "relative", height: 14, borderRadius: 7, background, touchAction: "none" }}
          onPointerDown={(e) => {
            dragging.current = true;
            e.currentTarget.setPointerCapture(e.pointerId);
            set(valueAt(e.clientX));
          }}
          onPointerMove={(e) => dragging.current && set(valueAt(e.clientX))}
          onPointerUp={() => (dragging.current = false)}
          onPointerCancel={() => (dragging.current = false)}
        >
          <div
            style={{
              position: "absolute",
              left: `${pct}%`,
              top: "50%",
              width: focused ? 22 : 18,
              height: focused ? 22 : 18,
              transform: "translate(-50%, -50%)",
              borderRadius: "50%",
              border: "3px solid #fff",
              boxShadow: focused ? "0 0 0 3px #1a9fff" : "0 0 0 1px rgba(0,0,0,.5), 0 1px 3px rgba(0,0,0,.6)",
              boxSizing: "border-box",
            }}
          />
        </div>
      </Focusable>
    </Field>
  );
}

function LightsSection() {
  const [lights, setState] = useState<Lights | null>(null);
  const [hs, setHs] = useState<[number, number]>([0, 0]);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const pending = useRef<Partial<Lights>>({});

  useEffect(() => {
    getLights().then((l) => {
      setState(l);
      setHs(rgbToHs(l.color));
    });
    const poll = setInterval(() => getLights().then((l) => setState((s) => (s ? { ...s, ambilight_status: l.ambilight_status, error: l.error, paused: l.paused, firmware: l.firmware } : l))), 3000);
    return () => {
      clearInterval(poll);
      clearTimeout(timer.current);
    };
  }, []);

  const change = useCallback((changes: Partial<Lights>, delay = 0) => {
    setState((s) => (s ? { ...s, ...changes } : s));
    pending.current = { ...pending.current, ...changes };
    clearTimeout(timer.current);
    timer.current = setTimeout(async () => {
      const send = pending.current;
      pending.current = {};
      const next = await setLights(send);
      setState((s) => (s ? { ...s, ambilight_status: next.ambilight_status, error: next.error } : next));
    }, delay);
  }, []);

  if (!lights) return null;
  const mode = lights.mode;
  const pure = rgbCss(hsvToRgb(hs[0], 100));
  const colorSwatch = rgbCss(hsvToRgb(hs[0], hs[1]));
  // Brightness runs from black to the chosen color; with no single color (rainbow, ambilight) to white.
  const brightTo = mode === "static" || mode === "breathing" ? colorSwatch : "#fff";

  return (
    <>
    <PanelSection>
      <PanelSectionRow>
        <DropdownItem
          label="Mode"
          rgOptions={LIGHT_MODES}
          selectedOption={mode}
          onChange={(o: { data: Lights["mode"] }) => change({ mode: o.data })}
        />
      </PanelSectionRow>
      {lights.paused && <PanelSectionRow>Paused while the controller firmware is updated.</PanelSectionRow>}
      {mode === "untouched" && (
        <PanelSectionRow>
          The lights are left as they are. Pick a mode to control them from here (turn off any other
          lighting plugin first).
        </PanelSectionRow>
      )}
      {mode === "ambilight" && (
        <PanelSectionRow>{AMBILIGHT_STATUS[lights.ambilight_status ?? "idle"] ?? lights.ambilight_status}</PanelSectionRow>
      )}
      {lights.error && mode !== "untouched" && <PanelSectionRow>Lights: {lights.error}</PanelSectionRow>}
      {mode === "ambilight" && (
        <>
          <PanelSectionRow>
            <SliderField
              label="Vividness"
              value={lights.vividness}
              min={0}
              max={100}
              step={1}
              showValue
              onChange={(v: number) => change({ vividness: v })}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <SliderField
              label="Smoothing"
              value={lights.smoothing}
              min={0}
              max={95}
              step={1}
              showValue
              onChange={(v: number) => change({ smoothing: v })}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <SliderField
              label="Updates per Second"
              value={lights.fps}
              min={2}
              max={30}
              step={1}
              showValue
              onChange={(v: number) => change({ fps: v }, WRITE_DELAY_MS)}
            />
          </PanelSectionRow>
          {lights.firmware !== "stock" && <PanelSectionRow>
            <ToggleField
              label="One Color per LED"
              description="Needs the per-LED controller firmware. Off: one color per grip."
              checked={lights.per_led}
              onChange={(v: boolean) => change({ per_led: v })}
            />
          </PanelSectionRow>}
        </>
      )}
      {(mode === "static" || mode === "breathing" || mode === "ambilight") && (
        <>
          <PanelSectionRow>
            <GradientSlider
              label={mode === "ambilight" ? "Color When Not Capturing" : "Color"}
              swatch={colorSwatch}
              background={HUE_GRADIENT}
              value={hs[0]}
              min={0}
              max={359}
              onChange={(h: number) => {
                setHs([h, hs[1]]);
                change({ color: hsvToRgb(h, hs[1]) }, WRITE_DELAY_MS);
              }}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <GradientSlider
              label="Saturation"
              background={`linear-gradient(90deg, #fff, ${pure})`}
              value={hs[1]}
              min={0}
              max={100}
              showValue
              onChange={(s: number) => {
                setHs([hs[0], s]);
                change({ color: hsvToRgb(hs[0], s) }, WRITE_DELAY_MS);
              }}
            />
          </PanelSectionRow>
        </>
      )}
      {mode !== "untouched" && mode !== "off" && (
        <PanelSectionRow>
          <GradientSlider
            label="Brightness"
            background={`linear-gradient(90deg, #000, ${brightTo})`}
            value={lights.brightness}
            min={1}
            max={100}
            showValue
            onChange={(v: number) => change({ brightness: v }, mode === "ambilight" ? 0 : WRITE_DELAY_MS)}
          />
        </PanelSectionRow>
      )}
      {(mode === "breathing" || mode === "rainbow") && (
        <PanelSectionRow>
          <SliderField
            label="Speed"
            value={lights.speed}
            min={0}
            max={100}
            step={1}
            showValue
            onChange={(v: number) => change({ speed: v }, WRITE_DELAY_MS)}
          />
        </PanelSectionRow>
      )}
    </PanelSection>
    <PanelSection title="Legion Button">
      <LegionButtonLight lights={lights} change={change} />
    </PanelSection>
    </>
  );
}

const LEGION_MODES: { data: Lights["legion"]; label: string }[] = [
  { data: "follow", label: "Same as the Grips" },
  { data: "color", label: "Its Own Color" },
  { data: "off", label: "Off" },
];

function LegionButtonLight({ lights, change }: { lights: Lights; change: (c: Partial<Lights>, delay?: number) => void }) {
  const [hs, setHs] = useState<[number, number]>(rgbToHs(lights.legion_color));
  const swatch = rgbCss(hsvToRgb(hs[0], hs[1]));
  const pure = rgbCss(hsvToRgb(hs[0], 100));
  return (
    <>
      <PanelSectionRow>
        <DropdownItem
          label="Legion Button Light"
          rgOptions={LEGION_MODES}
          selectedOption={lights.legion}
          onChange={(o: { data: Lights["legion"] }) => change({ legion: o.data })}
        />
      </PanelSectionRow>
      {lights.legion === "color" && (
        <>
          <PanelSectionRow>
            <GradientSlider
              label="Legion Button Color"
              swatch={swatch}
              background={HUE_GRADIENT}
              value={hs[0]}
              min={0}
              max={359}
              onChange={(h: number) => {
                setHs([h, hs[1]]);
                change({ legion_color: hsvToRgb(h, hs[1]) }, WRITE_DELAY_MS);
              }}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <GradientSlider
              label="Legion Button Saturation"
              background={`linear-gradient(90deg, #fff, ${pure})`}
              value={hs[1]}
              min={0}
              max={100}
              showValue
              onChange={(v: number) => {
                setHs([hs[0], v]);
                change({ legion_color: hsvToRgb(hs[0], v) }, WRITE_DELAY_MS);
              }}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <GradientSlider
              label="Legion Button Brightness"
              background={`linear-gradient(90deg, #000, ${swatch})`}
              value={lights.legion_brightness}
              min={1}
              max={100}
              showValue
              onChange={(v: number) => change({ legion_brightness: v }, WRITE_DELAY_MS)}
            />
          </PanelSectionRow>
        </>
      )}
    </>
  );
}

type FirmwareJob = {
  active: boolean;
  phase: string;
  progress: number;
  message: string;
  error: string | null;
  model: string | null;
  target: "patched" | "stock" | null;
  simulated: boolean;
  blocks: number | null;
};
type Firmware = {
  connected: boolean;
  multiple: boolean;
  model: "2025" | "2026" | "g7" | null;
  mode: "running" | "bootloader" | null;
  pid: string | null;
  patched: boolean | null;
  hidraw: boolean;
  inputplumber: { profile: boolean; buttons: boolean | null } | null;
  flash_enabled: boolean;
  job: FirmwareJob;
  last_attempt: { model: string; target: "patched" | "stock" } | null;
};
type Target = "patched" | "stock";

const getFirmware = callable<[], Firmware>("get_firmware");
const installFirmware = callable<[model: string, target: Target], { job: FirmwareJob; error: string | null }>(
  "install_firmware",
);

const EXPERIMENTAL = "Experimental, never tried on a controller";
const padName = (model: string | null) => (model === "g7" ? "Legion G7" : `G9 ${model}`);
const TARGET_NAMES: Record<Target, string> = {
  patched: "Patched Firmware",
  stock: "Stock Lenovo Firmware",
};

function FlashModal({ closeModal, model, target }: { closeModal?: () => void; model: string; target: Target }) {
  const [job, setJob] = useState<FirmwareJob | null>(null);
  useEffect(() => {
    let alive = true;
    const poll = async () => {
      try {
        const f = await getFirmware();
        if (alive) setJob(f.job);
      } catch {
        // keep the last state: the backend may be busy for a moment
      }
    };
    poll();
    const timer = setInterval(poll, 500);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, []);

  const busy = !job || job.active;
  const failed = job?.phase === "failed";
  return (
    <ModalRoot
      bAllowFullSize
      bHideCloseIcon
      bDisableBackgroundDismiss
      onCancel={() => !busy && closeModal?.()}
      onEscKeypress={() => !busy && closeModal?.()}
    >
      <div style={{ padding: "8px 4px", display: "flex", flexDirection: "column", gap: 16, minHeight: "50vh" }}>
        <div style={{ fontSize: 24, fontWeight: "bold" }}>
          {padName(model)}: {TARGET_NAMES[target]}
          {model === "2026" && <div style={{ fontSize: 14, color: "#ffb84d" }}>{EXPERIMENTAL}</div>}
        </div>
        {busy && (
          <div
            style={{
              padding: 16,
              borderRadius: 6,
              background: "rgba(220, 60, 40, .25)",
              border: "1px solid rgba(255, 90, 60, .7)",
              fontSize: 20,
              fontWeight: "bold",
            }}
          >
            Do not unplug the controller. Do not turn off the tablet.
            <div style={{ fontSize: 14, fontWeight: "normal", marginTop: 6 }}>
              The controller disappears for a few tens of seconds: use the touch screen.
            </div>
          </div>
        )}
        {job?.simulated && (
          <div style={{ color: "#ffb84d" }}>Test mode: the controller is not written, the update is simulated.</div>
        )}
        <ProgressBarWithInfo
          nProgress={(job?.progress ?? 0) * 100}
          indeterminate={!job || (job.active && job.phase !== "flashing")}
          sOperationText={job?.message || "Starting…"}
        />
        {!busy && (
          <div style={{ fontSize: 18, color: failed ? "#ff7b6b" : "#7bd88f" }}>
            {failed
              ? `Not completed: ${job?.error}. If the controller stays without lights, it is waiting in its bootloader: open the plugin again to resume the update.`
              : job?.message}
          </div>
        )}
        <div style={{ marginTop: "auto" }}>
          <DialogButton disabled={busy} onClick={() => closeModal?.()}>
            {busy ? "Updating…" : "Close"}
          </DialogButton>
        </div>
      </div>
    </ModalRoot>
  );
}

// G7 with the patched firmware: Legion and M LEDs, one of the 3-bit RGB colours or following the mode.
const G7_COLORS: { data: number; label: string }[] = [
  { data: 255, label: "Follow the Mode" },
  { data: 0, label: "Off" },
  { data: 1, label: "Red" },
  { data: 2, label: "Green" },
  { data: 4, label: "Blue" },
  { data: 3, label: "Yellow" },
  { data: 5, label: "Pink" },
  { data: 6, label: "Cyan" },
  { data: 7, label: "White" },
];

function G7LightsSection({ state, write }: { state: State; write: (key: keyof State, value: number) => void }) {
  if (!state.features?.includes("g7_leds")) {
    return (
      <PanelSection>
        <PanelSectionRow>The Legion and M LED colors need the patched firmware (General → Firmware).</PanelSectionRow>
      </PanelSection>
    );
  }
  const pick = (key: "led_legion" | "led_m", label: string) => (
    <PanelSectionRow>
      <DropdownItem
        label={label}
        rgOptions={G7_COLORS}
        selectedOption={state[key] ?? 255}
        onChange={(o) => write(key, o.data)}
      />
    </PanelSectionRow>
  );
  return (
    <PanelSection>
      {pick("led_legion", "Legion Button")}
      {pick("led_m", "M Button")}
    </PanelSection>
  );
}

// G7 stick calibration over GCM 0C (as Start + Select + Home on the pad): centres, then ranges, then save.
function CalibrationModal({ closeModal, done }: { closeModal?: () => void; done: (s: State) => void }) {
  const [step, setStep] = useState<0 | 1>(0);
  const [busy, setBusy] = useState(false);
  const send = async (n: 1 | 2) => {
    setBusy(true);
    try {
      const s = await setSetting("calibration", n);
      if (!s.connected) {
        toaster.toast({ title: "UltraDeck G9", body: s.error ?? "Controller not found" });
        closeModal?.();
        return;
      }
      if (n === 1) setStep(1);
      else {
        done(s);
        closeModal?.();
      }
    } finally {
      setBusy(false);
    }
  };
  return (
    <ModalRoot bHideCloseIcon={step === 1} bDisableBackgroundDismiss onCancel={() => step === 0 && closeModal?.()}>
      <div style={{ padding: "8px 4px", display: "flex", flexDirection: "column", gap: 16 }}>
        <div style={{ fontSize: 24, fontWeight: "bold" }}>Stick Calibration</div>
        {step === 0 ? (
          <>
            <div>
              Leave both sticks and both triggers at rest, then press Start (with A or on the touch screen) without
              touching them: their centres are taken at that moment.
            </div>
            <div style={{ fontSize: 14, opacity: 0.8 }}>
              The dead zones go back to 5/100 for the sticks and 5–95 for the triggers.
            </div>
            <DialogButton disabled={busy} onClick={() => send(1)}>
              Start
            </DialogButton>
          </>
        ) : (
          <>
            <div>
              Turn both sticks round the edge a few times and pull both triggers fully. Then press Save (with A or on
              the touch screen).
            </div>
            <DialogButton disabled={busy} onClick={() => send(2)}>
              Save
            </DialogButton>
          </>
        )}
      </div>
    </ModalRoot>
  );
}

// Firmware status and update. In the General tab under its own title; on the "Controller not found"
// screen without one, so an update interrupted in the bootloader can be resumed.
function FirmwareSection({ title }: { title?: string }) {
  const [fw, setFw] = useState<Firmware | null>(null);
  const [risk, setRisk] = useState(false);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    setBusy(true);
    try {
      setFw(await getFirmware());
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  if (!fw) return <PanelSection title={title}><PanelSectionRow>Looking for the controller…</PanelSectionRow></PanelSection>;

  const model = fw.model;
  const g7 = model === "g7";
  const name = padName(model);
  const experimental = model === "2026";
  const locked = experimental && !risk;
  const canFlash = !!model && fw.hidraw && !fw.multiple && !fw.job.active;

  const start = async (target: Target) => {
    if (!model) return;
    const r = await installFirmware(model, target);
    if (r.error) {
      toaster.toast({ title: "UltraDeck G9", body: r.error });
      return;
    }
    const modal = showModal(<FlashModal model={model} target={target} />);
    modal.ClosedPromise.then(() => {
      forgetFirmwareKind();
      refresh();
    });
  };

  const confirm = (target: Target, resume = false) => {
    if (!model) return;
    showModal(
      <ConfirmModal
        strTitle={`${resume ? "Resume: " : ""}Install the ${TARGET_NAMES[target]}`}
        bDestructiveWarning
        strDescription={
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {experimental && <div style={{ color: "#ffb84d", fontWeight: "bold" }}>G9 2026: {EXPERIMENTAL}.</div>}
            <div>
              The official firmware is downloaded from Lenovo and checked
              {target === "patched" ? ", the patches are applied and the result is checked" : ""}. Then the
              controller restarts into its bootloader and{" "}
              {g7
                ? "its main chip is rewritten. Dead zones, triggers, paddles and LED colours are read first and written back afterwards."
                : "only the parts that change are rewritten."}
            </div>
            <div>
              During the update the lights and the controller settings are paused, and the controller disappears for a
              few tens of seconds. Do not unplug it and do not turn off the tablet.
            </div>
            <div>
              An interrupted update can be resumed from here, because the controller stays in its bootloader. But if
              the controller no longer starts at all, neither this plugin nor the Legion app can recover it: that needs
              the chip's download mode (MaskROM) and extra hardware.
            </div>
            {!fw.flash_enabled && <div style={{ color: "#ffb84d" }}>Test mode: the flash is simulated.</div>}
          </div>
        }
        strOKButtonText="Install"
        onOK={() => start(target)}
      />,
    );
  };

  const status = !fw.connected
    ? "Controller not found. Connect it in Android mode (blue light)."
    : fw.multiple
      ? "More than one controller is connected: leave only one."
      : fw.mode === "bootloader"
        ? `${name} waiting in its bootloader (${fw.pid})`
        : `${name} (${fw.pid}) · ${
            fw.patched === true ? "patched firmware" : fw.patched === false ? "stock firmware" : "firmware not recognised"
          }`;

  const ip = fw.inputplumber;
  const ipNote =
    fw.mode === "running" && ip && (!ip.profile || ip.buttons === false)
      ? !ip.profile
        ? `InputPlumber on this system has no profile for this controller (${fw.pid}): with the patched firmware the paddles and M do not reach Steam.`
        : `InputPlumber's map for this controller has no entries for the paddles and M (BTN_TRIGGER_HAPPY1–${g7 ? 4 : 3}): with the patched firmware they do not reach Steam.`
      : null;

  const resumeOrder: Target[] =
    fw.last_attempt?.target === "stock" ? ["stock", "patched"] : ["patched", "stock"];

  return (
    <PanelSection title={title}>
      <PanelSectionRow>{status}</PanelSectionRow>
      {experimental && (
        <PanelSectionRow>
          <div style={{ color: "#ffb84d", fontWeight: "bold" }}>{EXPERIMENTAL}</div>
        </PanelSectionRow>
      )}
      {!fw.flash_enabled && (
        <PanelSectionRow>
          <div style={{ color: "#ffb84d" }}>
            Test mode: everything runs up to the flash, which is simulated. The controller is not written.
          </div>
        </PanelSectionRow>
      )}
      {fw.mode === "bootloader" && (
        <PanelSectionRow>
          <div style={{ color: "#ff7b6b" }}>
            A firmware update was interrupted. The controller is waiting in its bootloader: install a firmware again to
            bring it back.
            {fw.last_attempt && ` The last attempt was the ${fw.last_attempt.target === "patched" ? "patched" : "stock"} firmware.`}
          </div>
        </PanelSectionRow>
      )}
      {fw.connected && !fw.multiple && !fw.hidraw && (
        <PanelSectionRow>
          The controller is on USB but its {fw.mode === "bootloader" ? "bootloader" : "vendor"} interface did not
          show up as a hidraw device: it cannot be updated from here.
        </PanelSectionRow>
      )}
      {ipNote && <PanelSectionRow>{ipNote}</PanelSectionRow>}
      {experimental && (
        <PanelSectionRow>
          <ToggleField label="I Understand the Risk" checked={risk} onChange={setRisk} />
        </PanelSectionRow>
      )}
      {fw.mode === "bootloader"
        ? resumeOrder.map((target) => (
            <PanelSectionRow key={target}>
              <ButtonItem layout="below" disabled={!canFlash || locked} onClick={() => confirm(target, true)}>
                Resume: {target === "patched" ? "Patched Firmware" : "Stock Firmware"}
              </ButtonItem>
            </PanelSectionRow>
          ))
        : (["patched", "stock"] as Target[])
            .filter((target) => (target === "patched" ? fw.patched !== true : fw.patched !== false))
            .map((target) => (
            <PanelSectionRow key={target}>
              <ButtonItem layout="below" disabled={!canFlash || locked} onClick={() => confirm(target)}>
                {target === "patched" ? "Install Patched Firmware" : "Back to Stock Firmware"}
              </ButtonItem>
            </PanelSectionRow>
          ))}
      {/* A running pad is found when the panel opens; this is for one being plugged in or in its bootloader. */}
      {fw.mode !== "running" && (
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={refresh} disabled={busy}>
            Look Again
          </ButtonItem>
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <div style={{ fontSize: 12, opacity: 0.8 }}>
          {g7
            ? "Patched firmware: L4, R4, M and Screenshot become buttons of their own, and the Legion and M LEDs get a color of their own."
            : "Patched firmware: the back paddles and M become buttons of their own, and each grip LED gets its own color."}
        </div>
      </PanelSectionRow>
    </PanelSection>
  );
}

// Trigger seen from the side, and a stick: drawn for the plugin, in the style of the Legion app.
const TriggerIcon = () => (
  <svg viewBox="0 0 24 24" width="1em" height="1em" fill="currentColor">
    <path d="M5.5 3h3.2v17H7a3 3 0 0 1-3-3V4.5A1.5 1.5 0 0 1 5.5 3z" />
    <path d="M10 3h1.6c3.2 0 5.3 2.7 6.4 6.6l2.2 8.1c.4 1.2-.5 2.3-1.7 2.3H10z" />
  </svg>
);

const StickIcon = () => (
  <svg viewBox="0 0 24 24" width="1em" height="1em" fill="currentColor">
    <path
      fillRule="evenodd"
      d="M13 2a5.5 5.5 0 1 1 0 11 5.5 5.5 0 0 1 0-11zm1.2 2.3a.9.9 0 0 0-.4 1.7 2.6 2.6 0 0 1 1.5 1.6.9.9 0 1 0 1.7-.6 4.4 4.4 0 0 0-2.5-2.6.9.9 0 0 0-.3-.1z"
    />
    <path d="M10.3 12.2l1.7.9-2.3 4.4-1.7-.9z" />
    <path d="M4 21.2c0-1.9 1.6-3.4 3.5-3.4h4.5c1.9 0 3.5 1.5 3.5 3.4v.3H4z" />
  </svg>
);

let lastTab = "lights";

function Content() {
  const [state, setState] = useState<State | null>(null);
  const [tab, setTab] = useState(lastTab);
  const [busy, setBusy] = useState(false);
  const timers = useRef<Record<string, ReturnType<typeof setTimeout>>>({});

  const apply = useCallback((next: State) => {
    if (!next.connected && next.error && !next.unsupported) toaster.toast({ title: "UltraDeck G9", body: next.error });
    setState(next);
  }, []);

  const refresh = useCallback(async () => {
    setBusy(true);
    try {
      apply(await getState());
    } finally {
      setBusy(false);
    }
  }, [apply]);

  useEffect(() => {
    refresh();
    return () => Object.values(timers.current).forEach(clearTimeout);
  }, [refresh]);

  const write = useCallback(
    (key: keyof State, value: number | boolean, delay = 0) => {
      setState((s) => (s ? { ...s, [key]: value } : s));
      clearTimeout(timers.current[key]);
      timers.current[key] = setTimeout(async () => {
        apply(await setSetting(key, Number(value)));
      }, delay);
    },
    [apply],
  );

  if (!state) {
    return (
      <PanelSection>
        <PanelSectionRow>Reading the controller…</PanelSectionRow>
      </PanelSection>
    );
  }

  if (!state.connected && state.unsupported) {
    return (
      <PanelSection title="Legion Controller">
        <PanelSectionRow>
          This controller ({state.unsupported}) is not supported yet: UltraDeck G9 leaves it alone.
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={refresh} disabled={busy}>
            Try Again
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  if (!state.connected) {
    return (
      <PanelSection title="Legion Controller">
        <PanelSectionRow>
          Controller not found. It must be connected in Android mode (blue light); from Xbox or DS5
          mode, hold View + Menu for 2 seconds.
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={refresh} disabled={busy}>
            Try Again
          </ButtonItem>
        </PanelSectionRow>
        {/* An interrupted update leaves the pad in its bootloader: it can be resumed from here. */}
        <FirmwareSection />
      </PanelSection>
    );
  }

  const range = (lowKey: keyof State, highKey: keyof State, label: string) => (
    <PanelSectionRow>
      <RangeSlider
        label={label}
        low={state[lowKey] as number}
        high={state[highKey] as number}
        onChange={(low, high, moved) =>
          moved === "low" ? write(lowKey, low, WRITE_DELAY_MS) : write(highKey, high, WRITE_DELAY_MS)
        }
      />
    </PanelSectionRow>
  );

  const toggle = (key: keyof State, label: string, description?: string) => (
    <PanelSectionRow>
      <ToggleField
        label={label}
        description={description}
        checked={!!state[key]}
        onChange={(v: boolean) => write(key, v)}
      />
    </PanelSectionRow>
  );

  // Older backends send no features: everything shows, as for a G9.
  const has = (f: Feature) => !state.features || state.features.includes(f);
  const g7 = state.pid === "3537:1129";

  const buttons = (
    <>
      <PaddlesSection macros={has("macros")} firmware={has("firmware")} />
      <PanelSection>
        {toggle("dpad_diagonal_lock", "D-pad Diagonal Lock")}
        {toggle("left_stick_dpad_swap", "Swap Left Stick and D-pad")}
        {toggle("layout_swapped", "Swap A↔B and X↔Y")}
        {has("button_swap") && <ButtonSwapToggle />}
      </PanelSection>
    </>
  );

  const general = (
    <>
      {has("vibration") && <PanelSection title="Vibration">
        <PanelSectionRow>
          <SliderField
            label="Grip Vibration"
            value={state.vibration ?? 3}
            min={0}
            max={4}
            step={1}
            notchCount={5}
            notchLabels={VIBRATION_LABELS.map((label, notchIndex) => ({ notchIndex, label }))}
            notchTicksVisible
            onChange={(v: number) => write("vibration", v, VIBRATION_DELAY_MS)}
          />
        </PanelSectionRow>
      </PanelSection>}
      <PanelSection title="Controller">
        <PanelSectionRow>
          {state.model ?? "Legion G9"} · Firmware {state.firmware} · GCM {state.gcm}
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            onClick={() =>
              showModal(
                <ConfirmModal
                  strTitle="Factory Defaults"
                  strDescription={
                    has("vibration")
                      ? "Puts the vibration, trigger, stick and button settings back to their factory values. Lights and back buttons are not touched."
                      : "Puts the trigger, stick and button settings back to their factory values. Back buttons are not touched."
                  }
                  strOKButtonText="Reset"
                  onOK={async () => apply(await factoryDefaults())}
                />,
              )
            }
          >
            Factory Defaults
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
      {has("firmware") && <FirmwareSection title="Firmware" />}
    </>
  );

  const tabs = [
    ...(has("lights")
      ? [{ id: "lights", title: "Lights", icon: <FaLightbulb />, content: <LightsSection /> }]
      : g7
        ? [{ id: "lights", title: "Lights", icon: <FaLightbulb />, content: <G7LightsSection state={state} write={(k, v) => write(k, v)} /> }]
        : []),
    {
      id: "triggers",
      title: "Triggers",
      icon: <TriggerIcon />,
      content: (
        <PanelSection>
          {toggle("quick_trigger_left", "LT Quick Trigger", QUICK_TRIGGER)}
          {toggle("quick_trigger_right", "RT Quick Trigger", QUICK_TRIGGER)}
          {range("left_trigger_start", "left_trigger_end", "LT Dead Zone")}
          {range("right_trigger_start", "right_trigger_end", "RT Dead Zone")}
        </PanelSection>
      ),
    },
    {
      id: "sticks",
      title: "Sticks",
      icon: <StickIcon />,
      content: (
        <PanelSection>
          {range("left_stick_inner", "left_stick_outer", "Left Stick Dead Zone")}
          {range("right_stick_inner", "right_stick_outer", "Right Stick Dead Zone")}
          {has("calibration") && (
            <PanelSectionRow>
              <ButtonItem layout="below" onClick={() => showModal(<CalibrationModal done={apply} />)}>
                Calibrate Sticks and Triggers
              </ButtonItem>
            </PanelSectionRow>
          )}
        </PanelSection>
      ),
    },
    { id: "buttons", title: "Buttons", icon: <LuGamepad2 />, content: buttons },
    { id: "general", title: "General", icon: <TbAdjustmentsHorizontal />, content: general },
  ];

  return <TabCarousel tabs={tabs} active={tab} onShow={(id) => { lastTab = id; setTab(id); }} />;
}

type TabDef = { id: string; title: string; icon: ReactElement; content: ReactElement };

const BUMPER_LEFT = 5;
const BUMPER_RIGHT = 6;
const DIR_DOWN = 10;
const PILL = "2em";

// Tab header in the style of Armada Control: the current tab (icon and name) in the middle, the
// previous and next ones as icons at the sides, LB/RB at the edges. LB/RB switch from anywhere in the
// panel; left/right switch while the header has the focus; down goes into the tab.
function TabCarousel({ tabs, active, onShow }: { tabs: TabDef[]; active: string; onShow: (id: string) => void }) {
  const index = Math.max(0, tabs.findIndex((t) => t.id === active));
  const at = (d: number) => tabs[(index + d + tabs.length) % tabs.length];
  const panel = useRef<any>(null);
  const focusPanel = useRef(false);

  const show = (d: number, intoPanel: boolean) => {
    focusPanel.current = intoPanel;
    onShow(at(d).id);
  };
  const enterPanel = () => panel.current?.TakeFocus?.(DIR_DOWN) || false;

  useEffect(() => {
    if (!focusPanel.current) return;
    focusPanel.current = false;
    setTimeout(enterPanel, 0);
  }, [index]);

  const steam: any = {}; // Steam navigation props that @decky/ui does not type
  const header: any = {
    onMoveLeft: () => (show(-1, false), true),
    onMoveRight: () => (show(1, false), true),
    onMoveDown: enterPanel,
  };

  const neighbour = (d: -1 | 1) => (
    <div
      onClick={() => show(d, false)}
      style={{
        display: "flex",
        alignItems: "center",
        padding: "6px 10px",
        opacity: 0.75,
        background: "rgba(255,255,255,.08)",
        borderRadius: d < 0 ? `0 ${PILL} ${PILL} 0` : `${PILL} 0 0 ${PILL}`,
      }}
    >
      {at(d).icon}
    </div>
  );

  const bumper = (label: string) => (
    <span
      style={{
        fontSize: 10,
        fontWeight: "bold",
        padding: "1px 4px",
        borderRadius: 3,
        border: "1px solid rgba(255,255,255,.45)",
        opacity: 0.8,
      }}
    >
      {label}
    </span>
  );

  return (
    <Focusable
      flow-children="column"
      onButtonDown={(evt) => {
        const b = evt.detail.button;
        if (b !== BUMPER_LEFT && b !== BUMPER_RIGHT) return;
        evt.preventDefault();
        evt.stopPropagation();
        show(b === BUMPER_LEFT ? -1 : 1, true);
      }}
      actionDescriptionMap={{ [BUMPER_LEFT]: at(-1).title, [BUMPER_RIGHT]: at(1).title }}
    >
      <Focusable
        {...header}
        flow-children="row"
        noFocusRing
        style={{
          position: "sticky",
          top: 0,
          zIndex: 2,
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 6,
          padding: "4px 0 8px",
          background: "inherit",
        }}
      >
        {bumper("LB")}
        {neighbour(-1)}
        <Focusable
          onActivate={enterPanel}
          style={{
            flex: 1,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            gap: 8,
            padding: "6px 12px",
            borderRadius: PILL,
            background: "rgba(255,255,255,.16)",
            fontWeight: "bold",
          }}
        >
          {at(0).icon}
          <span>{at(0).title}</span>
        </Focusable>
        {neighbour(1)}
        {bumper("RB")}
      </Focusable>
      <Focusable key={at(0).id} {...steam} navRef={panel} flow-children="column" noFocusRing>
        {at(0).content}
      </Focusable>
    </Focusable>
  );
}

export default definePlugin(() => {
  // Stop the screen capture before the system sleeps, and put the lights back after it wakes.
  const suspend = SteamClient?.User?.RegisterForPrepareForSystemSuspendProgress?.(({ state }: { state: number }) => {
    if (state === 1) prepareSuspend().catch(() => undefined);
  });
  const resume = SteamClient?.System?.RegisterForOnResumeFromSuspend?.(() => {
    setTimeout(() => resumeLights().catch(() => undefined), 2000);
  });
  return {
    name: "UltraDeck G9",
    titleView: <div className={staticClasses.Title}>UltraDeck G9</div>,
    content: <Content />,
    icon: <FaGamepad />,
    onDismount() {
      suspend?.unregister();
      resume?.unregister();
    },
  };
});
