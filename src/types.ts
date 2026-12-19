// Типи стану, який повертає бекенд (get_status)

export type Settings = {
  enabled: boolean;
  mode: string;
  bat_mode?: string;
  ac_mode?: string;
  fg_tool?: "mako" | "none";
  auto_tdp?: "battery" | "always" | "off";
  autotune: boolean;
  no_deck_mode?: boolean;
  clean_picture?: boolean;
  ue5_tweak?: boolean;
  idle_fps?: boolean;
  skip_intros?: boolean;
  stable_mode?: boolean;
  boost_ab?: boolean;
  vrr_eco?: boolean;
  dock_auto?: boolean;
  dock_audio?: boolean;
  tv_max_height?: number;
  /** тихий режим (0.91): off | quiet | max_quiet */
  quiet?: "off" | "quiet" | "max_quiet";
};

export type Tune = {
  appid: string;
  engine: string | null;
  state: "tuning" | "done" | "cpu" | "off" | "wait" | "user";
  level: number | null;
  steps: number | null;
  note: string;
  summary: string;
  bound?: "cpu" | "gpu" | null;
  gpu_load?: number | null;
};

export type Status = {
  limit_live?: boolean | null;
  limit_note?: string;
  limit_via?: "mako" | "mango" | "gamescope" | null;
  ue5_crashed?: boolean;
  ue5_crashed_appid?: string | null;
  /** уроки падінь вибраної гри (0.92): що AutoFPS вимкнув сам */
  lessons?: { appid: string; items: { var: string; label: string; why: string; state: string }[] } | null;
  fg_launchers?: { mako?: string };
  device: { id: string; label: string; tiers: number[]; max_hz: number; quality_target: number; res: [number, number]; vrr?: boolean };
  settings: Settings;
  appid: string | null;
  phase: string;
  base: number;
  mult: number;
  out: number;
  fps_now: number | null;
  message: string;
  tune: Tune | null;
  events: { t: number; title: string; body: string }[];
  power?: {
    ac: boolean;
    battery: number | null;
    tdp_available: boolean;
    level: string | null;
    tdp_state: string;
    telemetry?: { temp: number | null; watts: number | null };
    hot?: boolean;
    mode: string;
  };
  graphics_target?: number;
  /** плавність кадрів за останні ~2 хв чистої гри (0.90) */
  smooth?: { avg: number; low1: number; stutters_min: number; verdict: "good" | "mid" | "bad" | null; secs: number } | null;
  /** порада про генерацію кадрів MAKO (0.90) */
  fg_advice?: string;
  battery?: { watts: number; wh: number; discharging: boolean; minutes: number | null; charge_w?: number } | null;
  energy?: Energy | null;
  forecast?: { w: number; min_now: number | null; min_full: number | null; n: number } | null;
  render?: string;
  /** тихий режим (0.91): загальний, для вибраної гри, що діє зараз */
  quiet?: {
    mode: "off" | "quiet" | "max_quiet";
    appid: string | null;
    game_off: boolean;
    active: "off" | "quiet" | "max_quiet" | null;
    temp_target: number | null;
    ceil: string | null;
    res: string | null;
    /** 0.95: 1440×900 очікувалась, а гра (OptiScaler.log) виводить рідну — пояснення замість «гра йде в 1440×900» */
    res_note?: string | null;
  };
};

export type Energy = {
  sys?: number | null;
  soc?: number | null;
  gfx?: number | null;
  cpu?: number | null;
  misc?: number | null;
  rest?: number | null;
  br?: number | null;
  throttle?: "power" | "hot" | null;
  mako?: number | null;
  prof?: string;
};

export type Game = { appid: number; name: string; enabled: boolean; seen: number; shortcut?: boolean; launcher?: string };
