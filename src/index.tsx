import {
  ButtonItem,
  ConfirmModal,
  DropdownItem,
  Field,
  Focusable,
  PanelSection,
  PanelSectionRow,
  SliderField,
  ToggleField,
  showModal,
  staticClasses,
} from "@decky/ui";
import { callable, definePlugin, toaster } from "@decky/api";
import { ReactElement, useCallback, useEffect, useRef, useState } from "react";
import { FaGamepad, FaLightbulb } from "react-icons/fa";
import { LuGamepad2 } from "react-icons/lu";
import { TbAdjustmentsHorizontal } from "react-icons/tb";

type State = {
  connected: boolean;
  error?: string;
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
};

const getButtonSwap = callable<[], { swapped: boolean; error: string | null }>("get_button_swap");
const setButtonSwap = callable<[on: boolean], { swapped: boolean; error: string | null }>("set_button_swap");

function ButtonSwapToggle() {
  const [swapped, setSwapped] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    getButtonSwap().then((r) => setSwapped(r.swapped));
  }, []);
  if (swapped === null) return null;
  return (
    <PanelSectionRow>
      <ToggleField
        label="Swap Legion and M"
        description="Legion opens the Quick Access menu, M is the Steam button. The controller reconnects for a moment."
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

type Paddle = { paddle: number; target: number };
type Paddles = {
  connected: boolean;
  error?: string;
  paddles?: Record<string, Paddle>;
  targets?: { code: number; name: string }[];
};

const getPaddles = callable<[], Paddles>("get_paddles");
const setPaddle = callable<[paddle: number, target: number], Paddles>("set_paddle");

const PADDLE_NAMES: Record<string, string> = {
  L4: "Left top paddle (L4)",
  R4: "Right top paddle (R4)",
  L5: "Left bottom paddle (L5)",
  R5: "Right bottom paddle (R5)",
};
const UNMAPPED = 0;
const MACRO = 0xff;

function PaddlesSection() {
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

  const options = [{ data: UNMAPPED, label: "Nothing (own button)" }, ...keys];
  // A macro recorded with the Legion app shows as such; choosing anything else replaces it.
  const withMacro = [...options, { data: MACRO, label: "Macro (Legion app)" }];

  return (
    <PanelSection title="Back paddles">
      <PanelSectionRow>
        Use this if you have the stock firmware. If you have the custom firmware, the paddles are
        buttons of their own (L4, R4, L5, R5): set them in Steam's controller settings and leave them
        on Nothing here.
      </PanelSectionRow>
      {Object.entries(state.paddles).map(([name, p]) => (
        <div key={name}>
          <PanelSectionRow>
            <DropdownItem
              label={PADDLE_NAMES[name] ?? name}
              rgOptions={p.target === MACRO ? withMacro : options}
              selectedOption={p.target}
              disabled={busy}
              onChange={async (o: { data: number }) => {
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

const VIBRATION_LABELS = ["Off", "25%", "50%", "75%", "100%"];
const WRITE_DELAY_MS = 500; // sliders write once they stop moving: the pad stores every write in flash
const VIBRATION_DELAY_MS = 150; // five notches: short wait, so the buzz follows the slider

const LIGHT_MODES: { data: Lights["mode"]; label: string }[] = [
  { data: "untouched", label: "Not controlled" },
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

const DIR_LEFT = 11;
const DIR_RIGHT = 12;

type RangeProps = {
  label: string;
  low: number;
  high: number;
  lowName: string;
  highName: string;
  onChange: (low: number, high: number, moved: "low" | "high") => void;
};

// One bar with two handles. Controller: left/right moves the highlighted handle, A switches handle.
// Touch: drag the handle nearest to the finger.
function RangeSlider({ label, low, high, lowName, highName, onChange }: RangeProps) {
  const [active, setActive] = useState<"low" | "high">("low");
  const [focused, setFocused] = useState(false);
  const track = useRef<HTMLDivElement>(null);
  const dragging = useRef<"low" | "high" | null>(null);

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
            {lowName} {low}%
          </span>
          <span style={{ color: focused && active === "high" ? "#fff" : undefined }}>
            {highName} {high}%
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
        onOKActionDescription={active === "low" ? `Select ${highName.toLowerCase()}` : `Select ${lowName.toLowerCase()}`}
        onGamepadDirection={(evt) => {
          const b = evt.detail.button;
          if (b !== DIR_LEFT && b !== DIR_RIGHT) return;
          evt.preventDefault();
          evt.stopPropagation();
          const step = (b === DIR_RIGHT ? 1 : -1) * (evt.detail.is_repeat ? 2 : 1);
          move(active, (active === "low" ? low : high) + step);
        }}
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
    const poll = setInterval(() => getLights().then((l) => setState((s) => (s ? { ...s, ambilight_status: l.ambilight_status, error: l.error } : l))), 3000);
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
  const colorSwatch = `rgb(${hsvToRgb(hs[0], hs[1]).join(",")})`;

  return (
    <PanelSection>
      <PanelSectionRow>
        <DropdownItem
          label="Mode"
          rgOptions={LIGHT_MODES}
          selectedOption={mode}
          onChange={(o: { data: Lights["mode"] }) => change({ mode: o.data })}
        />
      </PanelSectionRow>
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
      {(mode === "static" || mode === "breathing" || mode === "ambilight") && (
        <>
          <PanelSectionRow>
            <SliderField
              label={mode === "ambilight" ? "Color with no game" : "Color"}
              description={<div style={{ height: 10, borderRadius: 4, background: colorSwatch }} />}
              value={hs[0]}
              min={0}
              max={359}
              step={1}
              onChange={(h: number) => {
                setHs([h, hs[1]]);
                change({ color: hsvToRgb(h, hs[1]) }, WRITE_DELAY_MS);
              }}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <SliderField
              label="Saturation"
              value={hs[1]}
              min={0}
              max={100}
              step={1}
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
          <SliderField
            label="Brightness"
            value={lights.brightness}
            min={1}
            max={100}
            step={1}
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
      <LegionButtonLight lights={lights} change={change} />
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
              label="Updates per second"
              value={lights.fps}
              min={2}
              max={30}
              step={1}
              showValue
              onChange={(v: number) => change({ fps: v }, WRITE_DELAY_MS)}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField
              label="One color per LED"
              description="Needs the per-LED controller firmware. Off: one color per grip."
              checked={lights.per_led}
              onChange={(v: boolean) => change({ per_led: v })}
            />
          </PanelSectionRow>
        </>
      )}
    </PanelSection>
  );
}

const LEGION_MODES: { data: Lights["legion"]; label: string }[] = [
  { data: "follow", label: "Same as the grips" },
  { data: "color", label: "Its own color" },
  { data: "off", label: "Off" },
];

function LegionButtonLight({ lights, change }: { lights: Lights; change: (c: Partial<Lights>, delay?: number) => void }) {
  const [hs, setHs] = useState<[number, number]>(rgbToHs(lights.legion_color));
  const swatch = `rgb(${hsvToRgb(hs[0], hs[1]).join(",")})`;
  return (
    <>
      <PanelSectionRow>
        <DropdownItem
          label="Legion button light"
          rgOptions={LEGION_MODES}
          selectedOption={lights.legion}
          onChange={(o: { data: Lights["legion"] }) => change({ legion: o.data })}
        />
      </PanelSectionRow>
      {lights.legion === "color" && (
        <>
          <PanelSectionRow>
            <SliderField
              label="Legion button color"
              description={<div style={{ height: 10, borderRadius: 4, background: swatch }} />}
              value={hs[0]}
              min={0}
              max={359}
              step={1}
              onChange={(h: number) => {
                setHs([h, hs[1]]);
                change({ legion_color: hsvToRgb(h, hs[1]) }, WRITE_DELAY_MS);
              }}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <SliderField
              label="Legion button saturation"
              value={hs[1]}
              min={0}
              max={100}
              step={1}
              showValue
              onChange={(v: number) => {
                setHs([hs[0], v]);
                change({ legion_color: hsvToRgb(hs[0], v) }, WRITE_DELAY_MS);
              }}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <SliderField
              label="Legion button brightness"
              value={lights.legion_brightness}
              min={1}
              max={100}
              step={1}
              showValue
              onChange={(v: number) => change({ legion_brightness: v }, WRITE_DELAY_MS)}
            />
          </PanelSectionRow>
        </>
      )}
    </>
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
    if (!next.connected && next.error) toaster.toast({ title: "UltraDeck G9", body: next.error });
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

  if (!state.connected) {
    return (
      <PanelSection title="Legion G9">
        <PanelSectionRow>
          Controller not found. It must be connected in Android mode (blue light); from Xbox or DS5
          mode, hold View + Menu for 2 seconds.
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={refresh} disabled={busy}>
            Try again
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  const range = (lowKey: keyof State, highKey: keyof State, label: string, lowName: string, highName: string) => (
    <PanelSectionRow>
      <RangeSlider
        label={label}
        low={state[lowKey] as number}
        high={state[highKey] as number}
        lowName={lowName}
        highName={highName}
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

  const buttons = (
    <>
      <PanelSection>
        {toggle("dpad_diagonal_lock", "D-pad diagonal lock")}
        {toggle("left_stick_dpad_swap", "Swap left stick and D-pad")}
        {toggle("layout_swapped", "Swap A↔B and X↔Y")}
        <ButtonSwapToggle />
      </PanelSection>
      <PaddlesSection />
    </>
  );

  const general = (
    <>
      <PanelSection title="Vibration">
        <PanelSectionRow>
          <SliderField
            label="Grip vibration"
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
      </PanelSection>
      <PanelSection title="Controller">
        <PanelSectionRow>
          Firmware {state.firmware} · GCM {state.gcm}
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={refresh} disabled={busy}>
            Read again
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            onClick={() =>
              showModal(
                <ConfirmModal
                  strTitle="Factory defaults"
                  strDescription="Puts the vibration, trigger, stick and button settings back to their factory values. Lights and back buttons are not touched."
                  strOKButtonText="Reset"
                  onOK={async () => apply(await factoryDefaults())}
                />,
              )
            }
          >
            Factory defaults
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
    </>
  );

  const tabs = [
    { id: "lights", title: "Lights", icon: <FaLightbulb />, content: <LightsSection /> },
    {
      id: "triggers",
      title: "Triggers",
      icon: <TriggerIcon />,
      content: (
        <PanelSection>
          {toggle("quick_trigger_left", "LT quick trigger", "Needs the trigger switch on long travel")}
          {toggle("quick_trigger_right", "RT quick trigger", "Needs the trigger switch on long travel")}
          {range("left_trigger_start", "left_trigger_end", "LT travel", "Start", "End")}
          {range("right_trigger_start", "right_trigger_end", "RT travel", "Start", "End")}
        </PanelSection>
      ),
    },
    {
      id: "sticks",
      title: "Sticks",
      icon: <StickIcon />,
      content: (
        <PanelSection>
          {range("left_stick_inner", "left_stick_outer", "Left stick", "Dead zone", "Outer")}
          {range("right_stick_inner", "right_stick_outer", "Right stick", "Dead zone", "Outer")}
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
