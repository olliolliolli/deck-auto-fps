// Типи стану, який повертає бекенд (get_status)

export type Settings = {
  enabled: boolean;
  mode: string;
  bat_mode?: string;
  ac_mode?: string;
  fg_tool?: "mako";
  auto_tdp?: "battery" | "always" | "off";
  autotune: boolean;
  no_deck_mode?: boolean;
  clean_picture?: boolean;
  ue5_tweak?: boolean;
  skip_intros?: boolean;
  stable_mode?: boolean;
  boost_ab?: boolean;
  vrr_eco?: boolean;
  dock_auto?: boolean;
  dock_audio?: boolean;
  tv_max_height?: number;
  /** тихий режим (0.91): off | quiet | max_quiet */
  quiet?: "off" | "quiet" | "max_quiet";
  upscale_mode?: string;
  /** оновлення AutoFPS (1.0): stable — лише стабільні релізи; test — ще й тестові збірки з main */
  update_channel?: "stable" | "test";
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
  target?: number | null;
};

export type Device = {
  id: string;
  label: string;
  tiers: number[];
  max_hz: number;
  min_hz?: number;
  quality_target: number;
  /** рідна роздільність екрана; на невідомому пристрої може не прийти */
  res?: [number, number];
  vrr?: boolean;
  /** зараз гра йде на телевізорі (профіль ТВ) */
  tv?: boolean;
  start_level?: number;
};

export type Status = {
  /** get_status упав на бекенді — решти полів немає (1.0: меню не падає, показує плашку) */
  error?: string;
  limit_live?: boolean | null;
  limit_note?: string;
  limit_via?: "mako" | "mango" | "gamescope" | null;
  ue5_crashed?: boolean;
  ue5_crashed_appid?: string | null;
  /** уроки падінь вибраної гри (0.92): що AutoFPS вимкнув сам */
  lessons?: { appid: string; items: { var: string; label: string; why: string; state: string }[] } | null;
  fg_launchers?: { mako?: string };
  device: Device;
  settings: Settings;
  /** запущена гра (живі поля: phase, base, fps_now, power, energy, smooth, limit_* — про неї) */
  appid: string | null;
  /** 0.99.5: те саме, що appid, — явно «запущена гра» */
  running_appid?: string | null;
  /** 0.99.5: гра, для якої tune, limit, quiet, lessons, render, forecast (вибрана в меню) */
  selected_appid?: string | null;
  /** 0.99.5: вибрана гра зараз запущена */
  selected_running?: boolean;
  /** 0.99.5: ліміт FPS вибраної гри: своє значення гри («game») чи «як для всіх ігор» («all») */
  limit?: GameLimit;
  phase: string;
  base: number;
  mult: number;
  out: number;
  fps_now: number | null;
  mango_cap?: number;
  native_p10?: number;
  launch_option?: string;
  /** 1.0: «Підготувати до видалення» зроблено — обгортка нічого не змінює в іграх (банер «Увімкнути знову») */
  uninstall_prepared?: boolean;
  lsfg_launcher?: string;
  game_update?: unknown;
  message: string;
  tune: Tune | null;
  events: { t: number; title: string; body: string; crash?: boolean }[];
  power?: {
    ac: boolean;
    battery: number | null;
    tdp_available: boolean;
    level: string | null;
    tdp_state: string;
    telemetry?: { temp: number | null; watts: number | null };
    hot?: boolean;
    mode: string;
    kind?: string;
    levels?: number;
    level_i?: number | null;
    tdp_error?: string;
    gpu?: { available: boolean; state: string; clock: number | null; min: number | null; max: number | null; error: string };
  };
  graphics_target?: number;
  graphics_target_why?: string;
  /** 1.0.4: картка «Остання гра» вибраної гри (виміряне за минулу сесію) */
  last_game?: LastGame | null;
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

/** 1.0.4: підсумок останньої гри (advice_state.json → sum): усе виміряне, без прогнозів */
export type LastGame = {
  t?: number;
  dur?: number | null;
  /** виміряний FPS гри (середній за чисту гру) і ціль */
  fps?: number | null;
  target?: number | null;
  low1?: number | null;
  held_pct?: number | null;
  /** вати APU (і від мережі) / системи (лише від батареї) */
  soc_w?: number | null;
  sys_w?: number | null;
  /** пік заповнення відеопам'яті (частка) і її обсяг, ГБ */
  gtt_peak?: number | null;
  gtt_total_gb?: number | null;
  res?: string | null;
  render?: string | null;
  /** 1–2 рядки пояснення */
  why?: string[];
  /** 1.0.5: вибір живлення / турбо CPU (скільки ват заощаджено або чому турбо вимкнено) */
  power?: string | null;
  /** 1.0.6: домінантна причина ривків і адаптивна нижча ціль */
  spikes?: string | null;
  low?: string | null;
};

export type GameLimit = {
  /** що діє від батареї / від зарядки (з урахуванням свого значення гри) */
  bat: string;
  ac: string;
  bat_src: "game" | "all";
  ac_src: "game" | "all";
  /** загальне значення («для всіх ігор») */
  all_bat: string;
  all_ac: string;
  /** що діє зараз (за поточним джерелом живлення) і звідки */
  now: string;
  src: "game" | "all";
  /** 1.0.6: «дозволити нижче до N» (лише фіксований ліміт гри); збережена нижча ціль; варіанти нижньої межі */
  low_floor?: number | null;
  low_base?: number | null;
  low_opts?: number[];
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
