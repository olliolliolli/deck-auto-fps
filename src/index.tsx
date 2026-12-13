import {
  DialogButton,
  Focusable,
  Field,
  ModalRoot,
  PanelSection,
  PanelSectionRow,
  Router,
  showModal,
  SliderField,
  staticClasses,
  TextField,
  findModuleExport,
  useQuickAccessVisible,
} from "@decky/ui";
import { addEventListener, callable, definePlugin, removeEventListener, toaster } from "@decky/api";
import { memo, useEffect, useMemo, useRef, useState } from "react";
import { FaCog, FaLeaf, FaMagic } from "react-icons/fa";
import {
  addWrapper,
  hasWrapper,
  isOldWrapper,
  readLaunchOptions,
  removeFgLaunchers,
  removeWrapper,
  writeLaunchOptions,
} from "./launchOptions";

declare const SteamClient: any;

// ------------------------------------------------------------------ типи й виклики бекенда

type Settings = {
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
};

type Tune = {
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

type Status = {
  limit_live?: boolean | null;
  limit_note?: string;
  limit_via?: "mako" | "mango" | "gamescope" | null;
  ue5_crashed?: boolean;
  ue5_crashed_appid?: string | null;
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
  battery?: { watts: number; wh: number; discharging: boolean; minutes: number | null; charge_w?: number } | null;
  energy?: Energy | null;
  forecast?: { w: number; min_now: number | null; min_full: number | null; n: number } | null;
  render?: string;
};

type Energy = {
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
type AdviceItem = {
  id: string;
  title: string;
  body: string;
  gain_w?: number | null;
  gain_min?: number | null;
  action?: { kind: string; label?: string } | null;
};
type AdviceResp = { appid: string; items: AdviceItem[]; last?: (Energy & { fps?: number; dur?: number; t?: number }) | null; eco?: string | null };
const getAdvice = callable<[appid?: number | null], AdviceResp>("advice");
const adviceApply = callable<[appid: number, id: string], { ok: boolean; message: string }>("advice_apply");
const adviceDismiss = callable<[appid: number, id: string, days: number | null], boolean>("advice_dismiss");

type Game = { appid: number; name: string; enabled: boolean; seen: number; shortcut?: boolean; launcher?: string };
const gamePreset = callable<[appid: number], { name: string; mako: Record<string, Record<string, unknown>>; done: boolean } | null>("game_preset");
const gamePresetDone = callable<[appid: number, ok: boolean, note: string], boolean>("game_preset_done");

/** Перевірений набір MAKO для гри (Space Marine 2): MAKO створює профіль гри лише поки вона йде —
 *  тому під час гри (через хвилину) і лише якщо власного профілю гри в MAKO ще немає. */
async function applyMakoPreset(appid: number): Promise<void> {
  const p = await gamePreset(appid).catch(() => null);
  if (!p || p.done) return;
  const same = (cfg: Record<string, unknown> | undefined, want: Record<string, unknown>) =>
    !!cfg && Object.entries(want).every(([k, v]) => cfg[k] === v);
  let mine: string | null = null;                          // профіль, який створили саме ми
  for (let i = 0; i < 5; i++) {
    try {
      const pr = await makoCall<{ current_profile?: string; profile_details?: { profile_name: string; steam_app_id: string | number | null }[] }>("get_profiles");
      const own = pr.profile_details?.find((d) => String(d.steam_app_id) === String(appid));
      if (own && own.profile_name !== mine) {
        await gamePresetDone(appid, false, "у MAKO вже є профіль цієї гри — не чіпаю");
        return;
      }
      if (!mine) {
        // гра вже йде з налаштуваннями, що збігаються з набором (напр. у самого автора) — нічого не створюємо
        const cur = await makoCall<{ separate_power_modes?: boolean; config?: Record<string, unknown> }>("get_profile_config", pr.current_profile ?? "mako", "handheld");
        if (same(cur?.config, p.mako.handheld ?? {})) {
          await gamePresetDone(appid, true, "налаштування MAKO вже такі самі");
          return;
        }
        const r = await makoCall<{ success: boolean; profile_name?: string; message?: string; error?: string }>("capture_game_profile", String(appid), p.name, "mako");
        if (!r?.success || !r.profile_name) throw new Error(r?.error || "MAKO ще не бачить гру");
        if (!/created/i.test(r.message ?? "")) {
          await gamePresetDone(appid, false, `MAKO прив'язав наявний профіль «${r.profile_name}» — не чіпаю`);
          return;
        }
        mine = r.profile_name;
      }
      const cfg = await makoCall<{ separate_power_modes?: boolean }>("get_profile_config", mine, "");
      const modes: [string, Record<string, unknown>][] = cfg?.separate_power_modes
        ? [["handheld", p.mako.handheld ?? {}], ["docked", p.mako.docked ?? p.mako.handheld ?? {}]]
        : [["", p.mako.handheld ?? {}]];
      for (const [mode, fields] of modes) {
        const u = await makoCall<{ success: boolean; error?: string }>("update_profile_config_fields", mine, fields, mode);
        if (!u?.success) throw new Error(u?.error || "MAKO не зберіг налаштування");
      }
      await gamePresetDone(appid, true, mine);
      toaster.toast({
        title: "AutoFPS: MAKO",
        body: `${p.name}: перевірені налаштування MAKO (генерація ×2, режим Performance). Профіль «${mine}» — змінити можна у вкладці MAKO. Повністю діє з наступного запуску гри`,
      });
      return;
    } catch {
      /* MAKO не відповів / гра ще вантажиться — повтор */
    }
    await new Promise((res) => window.setTimeout(res, 20000));
    if (runningAppId() !== appid) return;
  }
}

type NexusDrive = { id: string; label: string; root: string; free_gb: number | null; ok: boolean; fs?: string };
type NexusInfo = { installed: boolean; ours?: boolean; path: string; install_root?: string; drives?: NexusDrive[]; version?: string | null; configured?: boolean; games?: number; running?: boolean; error?: string; latest?: { version: string }; latest_error?: string };
const nexusStatus = callable<[check?: boolean], NexusInfo>("nexus_status");
const nexusInstall = callable<[], { ok: boolean; version?: string; path?: string; error?: string }>("nexus_install");
const nexusSetRoot = callable<[drive: string], { ok: boolean; root?: string; error?: string }>("nexus_set_root");
const nexusRemove = callable<[], { ok: boolean; error?: string }>("nexus_remove");

function NexusSection() {
  const [nx, setNx] = useState<NexusInfo | null>(null);
  const [busy, setBusy] = useState("");
  const load = (check = false) => nexusStatus(check).then(setNx).catch(() => setNx(null));
  useEffect(() => {
    load();
  }, []);
  const addToSteam = async (path?: string) => {
    const exe = path || nx?.path;
    if (!exe) return;
    if ((await listGames()).some((g) => g.shortcut && g.name === "Xbox (Nexus)")) {
      toaster.toast({ title: "AutoFPS", body: "«Xbox (Nexus)» уже є в бібліотеці Steam" });
      return;
    }
    try {
      const id = await Promise.resolve(SteamClient.Apps.AddShortcut("Xbox (Nexus)", exe, exe.replace(/\/[^/]+$/, ""), ""));
      if (id) SteamClient.Apps.SetShortcutName?.(id, "Xbox (Nexus)");
      toaster.toast({ title: "AutoFPS", body: "Nexus додано в бібліотеку Steam («Xbox (Nexus)»)" });
    } catch (e) {
      toaster.toast({ title: "AutoFPS", body: `Steam не додав ярлик: ${String(e)}` });
    }
  };
  return (
    <PanelSection title="Xbox / Game Pass">
      <div style={C.card}>
        <div style={{ fontSize: "13px", fontWeight: 600 }}>
          {nx?.installed ? `Nexus Launcher${nx.version ? " " + nx.version : ""}` : "Nexus Launcher не встановлено"}
        </div>
        <div style={C.dim}>
          {nx?.installed
            ? `${nx.games ? `Ігор: ${nx.games}. ` : ""}Ігри Nexus додає в Steam сам — увімкни їм AutoFPS + MAKO кнопкою «FSR 4 + MAKO FG» або «Увімкнути з MAKO FG» у вкладці «Гра»`
            : "Неофіційний клієнт Xbox / PC Game Pass для Linux (справжні ігри, не стрімінг). Потрібен акаунт Microsoft"}
        </div>
      </div>
      {!nx?.installed && (
        <PanelSectionRow>
          <ActionButton
            disabled={!!busy}
            description="AutoFPS завантажить AppImage з GitHub (перевірить контрольні суми), без root. Неофіційний клієнт — на власний ризик для акаунта Microsoft"
            onClick={async () => {
              setBusy("Завантажую Nexus (~130 МБ)…");
              const r = await nexusInstall();
              toaster.toast({ title: "AutoFPS", body: r.ok ? `Nexus ${r.version} встановлено` : `Не вдалося: ${r.error}` });
              setBusy("");
              await load();
              if (r.ok) addToSteam(r.path);
            }}
          >
            {busy || "Встановити Nexus (Xbox / Game Pass)"}
          </ActionButton>
        </PanelSectionRow>
      )}
      {nx?.installed && (
        <>
          {nx.configured && (nx.drives?.length ?? 0) > 1 && (
            <>
              <Label>Куди ставити нові ігри</Label>
              <Pills
                options={(nx.drives ?? []).filter((d) => d.ok).map((d) => ({ id: d.id, label: `${d.label}${d.free_gb != null ? ` · ${d.free_gb} ГБ` : ""}` }))}
                value={(nx.drives ?? []).find((d) => nx.install_root && (nx.install_root + "/").startsWith(d.root + "/"))?.id ?? ""}
                onPick={async (id) => {
                  if (nx.running) {
                    toaster.toast({ title: "AutoFPS", body: "Спершу закрий Nexus — інакше він перезапише свої налаштування" });
                    return;
                  }
                  const r = await nexusSetRoot(id);
                  toaster.toast({ title: "AutoFPS", body: r.ok ? `Нові ігри Nexus — у ${r.root}` : `Не вдалося: ${r.error}` });
                  load();
                }}
              />
              <Note>Nexus підставить це місце на сторінці гри («Install location») — там його ще можна змінити для окремої гри. Уже встановлені ігри не переносяться</Note>
            </>
          )}
          <PanelSectionRow>
            <ActionButton onClick={() => addToSteam()} description="Ярлик «Xbox (Nexus)» у бібліотеці Steam — з нього входиш у акаунт і ставиш ігри">
              Додати Nexus у Steam
            </ActionButton>
          </PanelSectionRow>
          <Note>
            Перший вхід в акаунт Microsoft і встановлення рантайму — у режимі робочого столу (там же розблокуй гаманець KDE). Ігри став на SD-карту.
            Запускай гру з бібліотеки Steam, коли Nexus закритий, — інакше MAKO й ліміт FPS до неї не дійдуть. Перед видаленням гри в Nexus вимкни для неї AutoFPS.
            FSR 4 Lite для ігор Game Pass поки не ставиться
          </Note>
          <PanelSectionRow>
            <ActionButton
              danger
              disabled={!!busy || nx.running || !nx.ours}
              description={nx.ours ? "Прибирає лише програму — ігри, сейви й акаунт лишаються, але ярлики ігор не запускатимуться, доки не встановиш Nexus знову" : "Nexus ставив не AutoFPS — прибери його так само, як ставив"}
              onClick={async () => {
                const r = await nexusRemove();
                toaster.toast({ title: "AutoFPS", body: r.ok ? "Nexus прибрано" : `Не вдалося: ${r.error}` });
                load();
              }}
            >
              Прибрати Nexus
            </ActionButton>
          </PanelSectionRow>
        </>
      )}
    </PanelSection>
  );
}

const makoProfileCheck = callable<[appid: number], { own: boolean; fg: boolean | null; name?: string | null; default_fg?: boolean | null }>("mako_profile_check");
type HealthItem = { id: string; level: "ok" | "warn" | "error"; title: string; detail: string; fix: string | null };
type DisplayState = {
  external: { connector: string; w: number; h: number } | null;
  enabled: boolean;
  games: Record<string, string>;
  handheld: Record<string, string>;
  render?: [number, number] | null;
};
type HlxGame = {
  enabled: boolean;
  route: "direct" | "scaler" | null;
  ref: boolean;
  version: string;
  error: string;
  why: string;
  helixsr: boolean;
  anticheat: string;
  ac_risk?: string;
  ll?: boolean;
  ll_base?: number | null;
  vk?: boolean;
  preset_auto?: boolean;
  engine: string;
  capcom: boolean;
  busy?: string;
  old_opti?: boolean;
  ratio?: number;
  verdict: { ok: boolean; detail: string } | null;
};
type HlxStatus = { installed: string | null; latest: string | null; update: boolean; verified?: boolean; check_error: string; game: HlxGame | null };
type MakoInfo = {
  installed: boolean;
  plugin: string | null;
  renderer: string | null;
  latest: string | null;
  url: string;
  sha256: string;
  update: boolean;
  check_error: string;
  name: string;
};

const getStatus = callable<[appid?: number | null], Status>("get_status");
const setSetting = callable<[key: string, value: unknown], boolean>("set_setting");
const makoCapSaved = callable<[rec: { profile: string; mode: string; orig: number; ours: number }], boolean>("mako_cap_saved");
const makoCapResult = callable<[ok: boolean, err: string], boolean>("mako_cap_result");
const makoCapPending = callable<[], { recs?: Record<string, { profile: string; mode: string; orig: number; ours: number }> } | null>("mako_cap_pending");
const makoCapResend = callable<[], boolean>("mako_cap_resend");
const makoCapCleared = callable<[], boolean>("mako_cap_cleared");
const reprobe = callable<[], boolean>("reprobe");
const startTuning = callable<[], boolean>("start_tuning");
const retune = callable<[appid?: string], { ok: boolean; message: string }>("retune");
const listGames = callable<[], Game[]>("list_games");
const setGameEnabled = callable<[appid: number, enabled: boolean], boolean>("set_game_enabled");
const setGameResolution = callable<[appid: number, res: string], boolean>("set_game_resolution");
const restoreOriginal = callable<[], boolean>("restore_original");
const collectDiagnostics = callable<[], { ok: boolean; path?: string; error?: string }>("collect_diagnostics");
const displayState = callable<[], DisplayState>("display_state");
const displayRestored = callable<[], boolean>("display_restored");
const health = callable<[appid?: string | null], HealthItem[]>("health");
const healthFix = callable<[fixId: string], { ok: boolean; message: string }>("health_fix");
const hlxStatus = callable<[appid?: number | null], HlxStatus>("hlx_status");
const hlxEnable = callable<[appid: number, risk?: boolean], { ok: boolean; error?: string; route?: string; ref?: boolean; version?: string }>("hlx_enable");
const hlxDisable = callable<[appid: number], { ok: boolean; error?: string }>("hlx_disable");
const hlxUpdate = callable<[], { ok: boolean; error?: string; version?: string }>("hlx_update");
const hlxSetLl = callable<[appid: number, on: boolean], { ok: boolean; error?: string; ll?: boolean; base?: number | null }>("hlx_set_ll");
const hlxSetRatio = callable<[appid: number, ratio: number], { ok: boolean; error?: string; ratio?: number }>("hlx_set_ratio");
const optiDisable = callable<[appid: number], { ok: boolean; error?: string }>("opti_disable");
const makoStatus = callable<[force?: boolean], MakoInfo>("mako_status");
const audioState = callable<[appid?: number | null], { latency: number; known: boolean; speakers_awake: boolean; boost?: number; boost_choices?: number[] }>("audio_state");
const setSpeakerBoost = callable<[db: number], { ok: boolean; boost: number; error?: string }>("set_speaker_boost");
const setAudioLatency = callable<[appid: number, ms: number], { ok: boolean; error?: string }>("set_audio_latency");
const setSpeakersAwake = callable<[on: boolean], { ok: boolean; on?: boolean; error?: string }>("set_speakers_awake");
const restartAudio = callable<[], { ok: boolean; error?: string }>("restart_audio");
const qamSeen = callable<[key?: number], boolean>("qam_seen");
const ue5EnableGame = callable<[appid: string], { ok: boolean; error?: string }>("ue5_enable_game");
type RevertResp = { ok: boolean; done: number; skipped: string[]; errors: string[] };
const revertAll = callable<[], RevertResp>("revert_all");
type UpdInfo = {
  autofps?: { current: string; current_build?: number | null; latest: string | null; latest_build?: number | null; url: string; sha256: string; update: boolean; error: string };
  mako?: MakoInfo;
  hlx?: HlxStatus;
  error?: string;
};
const checkUpdates = callable<[], UpdInfo>("check_updates");

// MAKO має власний бекенд у Decky — його налаштування пишемо через його ж API (він сам перевіряє й
// зберігає conf.toml, тож нічого не перезатирається)
const MAKO = "MAKO - Frame Generation";
const deckyBackend = () => (window as any).DeckyBackend;
function makoCall<T>(method: string, ...args: unknown[]): Promise<T> {
  return deckyBackend().call("loader/call_plugin_method", MAKO, method, ...args);
}

// ------------------------------------------------------------------ вигляд

const C = {
  card: { background: "rgba(255,255,255,0.05)", borderRadius: "12px", padding: "10px 12px" } as const,
  dim: { fontSize: "12px", lineHeight: "16px", color: "#9aa7b8" } as const,
  label: {
    fontSize: "11px",
    fontWeight: 700,
    letterSpacing: "0.08em",
    color: "#8fa3bf",
    textTransform: "uppercase",
    margin: "12px 0 6px",
  } as const,
  accent: "#1a9fff",
  grad: "linear-gradient(135deg,#5b6cff,#b24bff)",     // фірмовий градієнт AutoFPS (як у значку)
  ok: "#4cd964",
  warn: "#ffb547",
  pill: "rgba(255,255,255,0.08)",
};

const PHASE: Record<string, string> = {
  idle: "очікування",
  waiting: "чекає кнопку",
  warmup: "розігрів",
  probe: "вимірювання",
  locked: "стабільно",
  manual: "вручну",
  disabled: "вимкнено",
};

function Note({ children }: { children: any }) {
  return <div style={{ ...C.dim, padding: "2px 0 6px" }}>{children}</div>;
}

function Label({ children }: { children: any }) {
  return <div style={C.label}>{children}</div>;
}

/** 100 → «1 год 40 хв» */
function hm(min: number): string {
  const h = Math.floor(min / 60);
  const m = Math.round(min % 60);
  return h ? `${h} год ${m} хв` : `${m} хв`;
}

function hhmm(t: number): string {
  const d = new Date(t * 1000);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function runningAppId(): number | null {
  const id = Number((Router as any).MainRunningApp?.appid);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

// обкладинка гри з локального кешу Steam (без інтернету)
function appOverview(appid: number): any {
  try {
    return (window as any).appStore?.GetAppOverviewByAppID(appid) ?? null;
  } catch {
    return null;
  }
}
function gameImage(appid: number): string | null {
  const o = appOverview(appid);
  if (o?.header_filename) return `/assets/${appid}/${o.header_filename}`;
  try {
    const v = (window as any).appStore?.GetCachedVerticalCapsuleURL?.(o);
    if (Array.isArray(v) && v.length) return v[0];
  } catch {
    /* немає в кеші */
  }
  return null;
}
function gameTitle(appid: number): string {
  return appOverview(appid)?.display_name ?? gameNames[appid] ?? `Гра ${appid}`;
}

function Check({ color, size = 18 }: { color: string; size?: number }) {
  return (
    <div
      style={{
        width: size,
        height: size,
        minWidth: size,
        borderRadius: "50%",
        background: color,
        color: "#fff",
        fontSize: size * 0.62,
        fontWeight: 800,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
      }}
    >
      ✓
    </div>
  );
}

function GameCard({ appid, running, enabled }: { appid: number | null; running: boolean; enabled: boolean | null }) {
  if (appid === null) return <div style={{ ...C.card, ...C.dim }}>Вибери гру нижче</div>;
  const img = gameImage(appid);
  return (
    <div style={{ display: "flex", gap: "10px", alignItems: "center" }}>
      {img ? (
        <img
          src={img}
          onError={(e) => ((e.target as HTMLImageElement).style.visibility = "hidden")}
          style={{ width: "92px", height: "43px", objectFit: "cover", borderRadius: "6px", background: "#1a2233" }}
        />
      ) : (
        <div style={{ width: "92px", height: "43px", borderRadius: "6px", background: "linear-gradient(135deg,#2b3a55,#1a2233)" }} />
      )}
      <div style={{ minWidth: 0 }}>
        <div style={{ fontSize: "15px", fontWeight: 700, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
          {gameTitle(appid)}
        </div>
        <div style={{ display: "flex", gap: "6px", alignItems: "center", marginTop: "3px", ...C.dim }}>
          {running ? (
            <>
              <Check color={C.ok} size={15} /> Запущена
            </>
          ) : enabled ? (
            <>
              <Check color={C.accent} size={15} /> AutoFPS увімкнено
            </>
          ) : enabled === false ? (
            "AutoFPS не увімкнено"
          ) : (
            "…"
          )}
        </div>
      </div>
    </div>
  );
}

function AdviceCard({ appid, running }: { appid: number | null; running: boolean }) {
  const [adv, setAdv] = useState<AdviceResp | null>(null);
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);
  const load = () => {
    const n = ++seq.current;
    if (appid === null) return setAdv(null);
    getAdvice(appid)
      .then((r) => n === seq.current && setAdv(r))
      .catch(() => n === seq.current && setAdv(null));
  };
  useEffect(load, [appid, running]);
  const it = adv?.items?.[0];
  if (!it || appid === null) return null;
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await fn();
    } finally {
      setBusy(false);
      load();
    }
  };
  return (
    <div style={{ ...C.card, marginTop: "10px", borderLeft: `3px solid ${C.ok}` }}>
      <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
        <FaLeaf color={C.ok} size={14} />
        <div style={{ fontSize: "13px", fontWeight: 800 }}>Порада: {it.title}</div>
      </div>
      <div style={{ ...C.dim, marginTop: "4px" }}>{it.body}</div>
      <Focusable style={{ display: "flex", gap: "6px", marginTop: "8px" }} flow-children="horizontal">
        {it.action && (
          <FButton
            disabled={busy}
            style={{ flex: 2, minWidth: 0, padding: "6px 0", borderRadius: "10px", fontSize: "13px", fontWeight: 700, background: C.ok, color: "#06210d" }}
            onClick={() =>
              act(async () => {
                const r = await adviceApply(appid, it.id);
                toaster.toast({ title: "AutoFPS", body: r.message });
              })
            }
          >
            {it.action.label ?? "Застосувати"}
          </FButton>
        )}
        <FButton
          disabled={busy}
          style={{ flex: 1, minWidth: 0, padding: "6px 0", borderRadius: "10px", fontSize: "12px", background: C.pill }}
          onClick={() => act(() => adviceDismiss(appid, it.id, 7))}
        >
          Не зараз
        </FButton>
        <FButton
          disabled={busy}
          style={{ flex: 1, minWidth: 0, padding: "6px 0", borderRadius: "10px", fontSize: "12px", background: C.pill }}
          onClick={() => act(() => adviceDismiss(appid, it.id, null))}
        >
          Не показувати
        </FButton>
      </Focusable>
    </div>
  );
}

function EnergySection({ st }: { st: Status }) {
  const appid = useSelected();
  const [adv, setAdv] = useState<AdviceResp | null>(null);
  useEffect(() => {
    let alive = true;
    if (appid === null) setAdv(null);
    else
      getAdvice(appid)
        .then((r) => alive && setAdv(r))
        .catch(() => alive && setAdv(null));
    return () => {
      alive = false;
    };
  }, [appid, !!st.appid]);
  const live = st.energy;
  const e: (Energy & { fps?: number }) | null | undefined = live?.soc != null ? live : adv?.last;
  if (!e || e.soc == null) {
    return (
      <PanelSection title="Енергія">
        <Note>Розклад споживання з'явиться після гри від батареї (≥5 хв): APU, графіка, процесор, екран і решта, частка MAKO</Note>
      </PanelSection>
    );
  }
  const total = e.sys ?? null;
  const parts = [
    { k: "Графіка", v: e.gfx != null && e.cpu != null && e.misc != null ? Math.max(0, (e.soc ?? 0) - (e.cpu ?? 0) - (e.misc ?? 0)) : null, c: "#1a9fff" },
    { k: "Процесор", v: e.cpu, c: "#ffb547" },
    { k: "SoC", v: e.misc, c: "#b48cff" },
    { k: "Екран і решта", v: e.rest, c: "#4cd964" },
  ].filter((p) => p.v != null && (p.v as number) > 0.05) as { k: string; v: number; c: string }[];
  const sum = parts.reduce((a, p) => a + p.v, 0) || 1;
  return (
    <PanelSection title={live?.soc != null ? "Енергія · зараз" : "Енергія · остання гра"}>
      <div style={C.card}>
        <div style={{ display: "flex", justifyContent: "space-between", fontSize: "13px" }}>
          <span>{total != null ? `Система ${total.toFixed(1)} Вт` : "Від зарядки — лише APU"}</span>
          <span style={C.dim}>APU {e.soc?.toFixed(1)} Вт</span>
        </div>
        <div style={{ display: "flex", height: "8px", borderRadius: "4px", overflow: "hidden", margin: "6px 0" }}>
          {parts.map((p) => (
            <div key={p.k} style={{ width: `${(p.v / sum) * 100}%`, background: p.c }} />
          ))}
        </div>
        {parts.map((p) => (
          <div key={p.k} style={{ display: "flex", justifyContent: "space-between", ...C.dim }}>
            <span style={{ color: p.c }}>■ {p.k}</span>
            <span>{p.v.toFixed(1)} Вт</span>
          </div>
        ))}
        {e.mako != null && <div style={C.dim}>MAKO: ≈{Math.round(e.mako * 100)} % роботи GPU</div>}
        {e.br != null && <div style={C.dim}>Яскравість {Math.round(e.br)} %</div>}
        {live?.throttle === "power" && <div style={{ ...C.dim, color: C.warn }}>APU упирається в ліміт потужності профілю</div>}
        {live?.throttle === "hot" && <div style={{ ...C.dim, color: "#ff6b6b" }}>APU обмежує частоти через температуру</div>}
      </div>
      {(adv?.items ?? []).slice(1).map((it) => (
        <div key={it.id} style={{ ...C.dim, padding: "6px 0 0" }}>
          • <b style={{ color: "#dfe6ef" }}>{it.title}</b> — {it.body}
        </div>
      ))}
      <Note>Порада щодо економії — у вкладці «Гра» після гри. Сам ліміт FPS вати майже не знижує: частоту тримає профіль живлення</Note>
    </PanelSection>
  );
}

// ------------------------------------------------------------------ масштабування екрана (gamescope)

/** Steam зберігає фільтр масштабування й різкість у налаштуваннях продуктивності (як у швидкому
 *  меню Steam → Продуктивність). Діє, коли гра рендерить нижче за роздільність екрана. */
function perfStore(): any {
  try {
    return (window as any).SystemPerfStore ?? findModuleExport((e: any) => e?.prototype?.SetSplitScalingScaler && e?.Get)?.Get?.();
  } catch {
    return null;
  }
}
const pv = (o: any, k: string) => (typeof o?.[k] === "function" ? o[k]() : o?.[k]);

function ScalingSection() {
  const read = () => {
    const p = perfStore();
    const st = p?.msgState;
    const per = pv(pv(st, "settings"), "per_app");
    const lim = p?.msgLimits ?? pv(st, "limits");
    if (!per || !lim) return null;
    return {
      filter: Number(pv(per, "split_scaling_filter") ?? 1),
      fsr: Number(pv(per, "fsr_sharpness") ?? 2),
      nis: Number(pv(per, "nis_sharpness") ?? 10),
      fsrMin: Number(pv(lim, "fsr_sharpness_min") ?? 0),
      fsrMax: Number(pv(lim, "fsr_sharpness_max") ?? 5),
      nisMin: Number(pv(lim, "nis_sharpness_min") ?? 0),
      nisMax: Number(pv(lim, "nis_sharpness_max") ?? 20),
      avail: ((pv(lim, "split_scaling_filters_available") as number[] | undefined) ?? [1, 3]).map(Number),
    };
  };
  const [sc, setSc] = useState(read);
  if (!sc) return null;
  const upd = (fill: (p: any) => void) => {
    try {
      const p = perfStore();
      const req = p.CreateSettingsUpdateRequest();          // активний профіль — як робить меню Steam
      fill(req.settings_delta().per_app(true));
      SteamClient.System.Perf.UpdateSettings(req.serializeBase64String());
      window.setTimeout(() => setSc(read()), 400);
    } catch (e) {
      toaster.toast({ title: "AutoFPS", body: `Steam не змінив масштабування: ${String(e)}` });
    }
  };
  const sharp = sc.filter === 3 ? "fsr" : sc.filter === 4 ? "nis" : null;
  return (
    <>
      <Label>Масштабування екрана</Label>
      <Pills
        options={[1, 2, 3, 4]
          .filter((f) => sc.avail.includes(f))
          .map((f) => ({ id: String(f), label: ({ 1: "Лінійне", 2: "Піксельне", 3: "FSR 1", 4: "NIS" } as Record<number, string>)[f] }))}
        value={String(sc.filter)}
        onPick={(v) => upd((x) => x.set_split_scaling_filter(Number(v)))}
      />
      {sharp && (
        <PanelSectionRow>
          <SliderField
            label={`Різкість ${sharp === "fsr" ? "FSR" : "NIS"}: ${sharp === "fsr" ? sc.fsr : sc.nis}`}
            value={sharp === "fsr" ? sc.fsr : sc.nis}
            min={sharp === "fsr" ? sc.fsrMin : sc.nisMin}
            max={sharp === "fsr" ? sc.fsrMax : sc.nisMax}
            step={1}
            onChange={(v: number) => upd((x) => (sharp === "fsr" ? x.set_fsr_sharpness(v) : x.set_nis_sharpness(v)))}
          />
        </PanelSectionRow>
      )}
      <Note>Коли гра рендерить нижче за екран (роздільність гри у «Ще» або в її меню) — чим добудовувати картинку. Для ігор без FSR 4. Те саме, що в меню Steam → Продуктивність</Note>
    </>
  );
}

function ProfileCard({ st }: { st: Status }) {
  const running = !!st.appid;
  const auto = ["auto", "vrr"].includes(st.power?.mode ?? st.settings.mode);
  const fps = st.power?.mode === "vrr" ? `VRR до ${st.device.max_hz}` : st.base ? `${st.base} FPS` : "—";
  const watts = st.battery?.discharging ? st.battery.watts : st.power?.telemetry?.watts;
  const sub = [
    running ? fps : `ліміт: ${auto ? "авто" : `${st.power?.mode} FPS`}`,
    st.mult > 1 ? `FG ×${st.mult}` : "",
    watts ? `${Math.round(watts)} Вт` : "",
    st.render ?? "",
    st.battery?.discharging && st.battery.minutes ? `батарея ≈${hm(st.battery.minutes)}` : "",
    !running && st.forecast?.min_now ? `у цій грі ≈${hm(st.forecast.min_now)}` : "",
  ].filter(Boolean);
  const title = running ? (PHASE[st.phase] ?? st.phase) : "готово до гри";
  // ліміт не діє зараз (MAKO ще не застосував / MangoHud — з наступного запуску)
  const limitWarn = running && (st.limit_live === false || !!st.limit_note);
  const chip = /наступного запуску/.test(st.limit_note ?? "") ? "з наступного запуску" : st.limit_via === "mako" ? "через MAKO" : "ліміт не діє";
  return (
    <div
      style={{
        border: `2px solid ${C.accent}`,
        background: "rgba(26,159,255,0.10)",
        borderRadius: "12px",
        padding: "10px 12px",
        display: "flex",
        gap: "10px",
        alignItems: "center",
        marginTop: "10px",
      }}
    >
      <Check color={C.accent} size={26} />
      <div style={{ minWidth: 0 }}>
        <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
          <div style={{ fontSize: "15px", fontWeight: 800, textTransform: "uppercase" }}>{title}</div>
          <div
            style={{
              fontSize: "10px",
              fontWeight: 800,
              padding: "2px 7px",
              borderRadius: "999px",
              background: C.accent,
              color: "#fff",
              textTransform: "uppercase",
            }}
          >
            {auto ? "авто" : "вручну"}
          </div>
          {limitWarn && (
            <div
              style={{
                fontSize: "10px",
                fontWeight: 800,
                padding: "2px 7px",
                borderRadius: "999px",
                background: "rgba(255,181,71,0.18)",
                border: `1px solid ${C.warn}`,
                color: C.warn,
                whiteSpace: "nowrap",
              }}
            >
              ⚠ {chip}
            </div>
          )}
        </div>
        <div style={{ ...C.dim, marginTop: "2px" }}>
          {sub.join(" • ")}
          {running && st.fps_now != null ? ` • зараз ${Math.round(st.fps_now)}` : ""}
        </div>
        {limitWarn && st.limit_note && <div style={{ ...C.dim, color: C.warn, marginTop: "2px" }}>{st.limit_note}</div>}
      </div>
    </div>
  );
}

/** Кнопка з помітною підсвіткою фокусу з геймпада: власний фон перекриває стандартну підсвітку
 *  Steam, тому рамку й сяйво малюємо самі. onGamepadFocus / onGamepadBlur прокидаються далі. */
function FButton({ style, onGamepadFocus, onGamepadBlur, ...rest }: any) {
  const [focus, setFocus] = useState(false);
  return (
    <DialogButton
      {...rest}
      noFocusRing
      onGamepadFocus={(e: any) => {
        setFocus(true);
        onGamepadFocus?.(e);
      }}
      onGamepadBlur={(e: any) => {
        setFocus(false);
        onGamepadBlur?.(e);
      }}
      style={{
        transition: "transform 0.08s, box-shadow 0.08s",
        ...style,
        ...(focus
          ? { outline: "2px solid #ffffff", outlineOffset: "-2px", boxShadow: "0 0 12px rgba(26,159,255,0.9)", transform: style?.width === "100%" ? "scale(1.02)" : "scale(1.05)" }
          : {}),
      }}
    />
  );
}

/** Кнопка дії в стилі плагіна (замість сірої ButtonItem Decky): на всю ширину, підсвітка фокусу,
 *  опис — під кнопкою. layout ігнорується (завжди «below»). */
function ActionButton({ children, description, disabled, onClick, danger }: any) {
  const warn = !!danger;
  return (
    <div data-afps-block style={{ width: "100%", margin: "6px 0" }}>
      <FButton
        disabled={disabled}
        onClick={onClick}
        style={{
          width: "100%",
          padding: "9px 10px",
          borderRadius: "10px",
          fontSize: "14px",
          fontWeight: 700,
          lineHeight: "18px",
          whiteSpace: "normal",
          background: warn ? "rgba(255,107,107,0.14)" : "rgba(26,159,255,0.16)",
          color: disabled ? "#7d8796" : warn ? "#ffb3b3" : "#e8f3ff",
          border: `1px solid ${warn ? "rgba(255,107,107,0.35)" : "rgba(26,159,255,0.45)"}`,
          opacity: disabled ? 0.6 : 1,
        }}
      >
        {children}
      </FButton>
      {description && <div style={{ ...C.dim, padding: "4px 2px 0" }}>{description}</div>}
    </div>
  );
}

/** Перемикач у кольорах AutoFPS (замість сірого ToggleField): назва ліворуч, доріжка з градієнтом
 *  плагіна праворуч; опис — під перемикачем, коли він у фокусі. why — чому вимкнено (видно завжди). */
function AToggle({ label, description, checked, onChange, disabled, why }: {
  label: string;
  description?: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  disabled?: boolean;
  why?: string;
}) {
  const [focus, setFocus] = useState(false);
  return (
    <div data-afps-block style={{ width: "100%", margin: "4px 0" }}>
      <FButton
        disabled={disabled}
        onClick={() => !disabled && onChange(!checked)}
        onGamepadFocus={() => setFocus(true)}
        onGamepadBlur={() => setFocus(false)}
        onMouseEnter={() => setFocus(true)}
        onMouseLeave={() => setFocus(false)}
        style={{
          width: "100%",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: "10px",
          padding: "9px 12px",
          borderRadius: "10px",
          background: C.pill,
          color: disabled ? "#7d8796" : "#e8f3ff",
          fontSize: "14px",
          fontWeight: 700,
          lineHeight: "18px",
          textAlign: "left",
          whiteSpace: "normal",
          opacity: disabled ? 0.7 : 1,
        }}
      >
        <span style={{ minWidth: 0 }}>{label}</span>
        <span
          style={{
            position: "relative",
            flex: "0 0 auto",
            width: "40px",
            height: "22px",
            borderRadius: "11px",
            background: checked && !disabled ? C.grad : "rgba(255,255,255,0.14)",
            boxShadow: checked && !disabled ? "0 0 8px rgba(150,90,255,0.55)" : "inset 0 1px 3px rgba(0,0,0,0.6)",
            transition: "background 0.15s",
          }}
        >
          <span
            style={{
              position: "absolute",
              top: "3px",
              left: checked ? "21px" : "3px",
              width: "16px",
              height: "16px",
              borderRadius: "50%",
              background: checked && !disabled ? "#fff" : "#9aa7b8",
              transition: "left 0.15s",
            }}
          />
        </span>
      </FButton>
      {why ? (
        <div style={{ ...C.dim, padding: "4px 2px 0", color: C.warn }}>{why}</div>
      ) : (
        focus && description && <div style={{ ...C.dim, padding: "4px 2px 0" }}>{description}</div>
      )}
    </div>
  );
}

/** Згорнутий блок «▸ Додатково»: вміст лише коли відкрито (стан пам'ятається між оновленнями). */
const moreOpen: Record<string, boolean> = {};
function MoreBlock({ id, title = "Додатково", children }: { id: string; title?: string; children: any }) {
  const [open, setOpen] = useState(!!moreOpen[id]);
  return (
    <>
      <FButton
        onClick={() => {
          moreOpen[id] = !open;
          setOpen(!open);
        }}
        style={{
          width: "100%",
          marginTop: "10px",
          padding: "7px 10px",
          borderRadius: "10px",
          background: "transparent",
          border: `1px solid ${C.pill}`,
          color: "#9aa7b8",
          fontSize: "13px",
          fontWeight: 700,
          textAlign: "left",
        }}
      >
        {open ? "▾" : "▸"} {title}
      </FButton>
      {open && <div style={{ paddingTop: "2px" }}>{children}</div>}
    </>
  );
}

type PickOpt<T> = { data: T; label: string; group?: string };

/** Вибір зі списку — модальне вікно в кольорах AutoFPS: ✓ біля вибраного, фокус одразу на ньому. */
function PickModal<T extends string | number>({ title, options, value, onPick, closeModal }: {
  title: string;
  options: PickOpt<T>[];
  value: T | null;
  onPick: (v: T) => void;
  closeModal?: () => void;
}) {
  let lastGroup: string | undefined;
  return (
    <ModalRoot closeModal={closeModal}>
      <Focusable
        style={{
          background: "linear-gradient(180deg, rgba(36,30,72,0.97), rgba(14,18,30,0.97))",
          border: "1px solid rgba(150,90,255,0.45)",
          borderRadius: "14px",
          padding: "12px",
          maxHeight: "70vh",
          overflowY: "auto",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "8px" }}>
          <div style={{ width: "6px", height: "18px", borderRadius: "3px", background: C.grad }} />
          <div style={{ fontSize: "16px", fontWeight: 800 }}>{title}</div>
        </div>
        {options.map((o, i) => {
          const head = o.group && o.group !== lastGroup ? o.group : null;
          lastGroup = o.group;
          const sel = o.data === value;
          return (
            <div key={`${String(o.data)}-${i}`}>
              {head && <div style={{ ...C.label, margin: i ? "10px 0 4px" : "0 0 4px" }}>{head}</div>}
              <FButton
                preferredFocus={sel}
                onClick={() => {
                  onPick(o.data);
                  closeModal?.();
                }}
                style={{
                  width: "100%",
                  margin: "2px 0",
                  padding: "8px 12px",
                  borderRadius: "10px",
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: "8px",
                  textAlign: "left",
                  fontSize: "14px",
                  fontWeight: sel ? 800 : 600,
                  background: sel ? C.grad : C.pill,
                  color: "#fff",
                }}
              >
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{o.label}</span>
                {sel && <span style={{ flexShrink: 0 }}>✓</span>}
              </FButton>
            </div>
          );
        })}
      </Focusable>
    </ModalRoot>
  );
}

/** Кнопка вибору: повна назва ліворуч, ▾ праворуч; список — у PickModal. */
function Select<T extends string | number>({ options, value, onPick, placeholder, title }: {
  options: PickOpt<T>[];
  value: T | null;
  onPick: (v: T) => void;
  placeholder: string;
  title: string;
}) {
  const cur = options.find((o) => o.data === value);
  return (
    <FButton
      onClick={() => showModal(<PickModal title={title} options={options} value={value} onPick={onPick} />)}
      style={{
        width: "100%",
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        gap: "8px",
        padding: "9px 12px",
        borderRadius: "10px",
        background: C.pill,
        color: "#dfe6ef",
        fontSize: "14px",
        fontWeight: 700,
        textAlign: "left",
      }}
    >
      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{cur?.label ?? placeholder}</span>
      <span style={{ color: C.accent, flexShrink: 0 }}>▾</span>
    </FButton>
  );
}

/** Кнопки-«пігулки» (як у концепті): навігація геймпадом вліво/вправо. */
function Pills({ options, value, onPick, small }: { options: { id: string; label: string }[]; value: string; onPick: (id: string) => void; small?: boolean }) {
  const long = !!small;
  return (
    <Focusable style={{ display: "flex", gap: "6px" }} flow-children="horizontal">
      {options.map((o) => (
        <FButton
          key={o.id}
          onClick={() => onPick(o.id)}
          style={{
            flex: 1,
            minWidth: 0,
            padding: long ? "8px 2px" : "8px 0",
            borderRadius: "10px",
            fontSize: long ? "12px" : "14px",
            lineHeight: "16px",
            whiteSpace: "normal",
            fontWeight: 700,
            background: o.id === value ? C.accent : C.pill,
            color: o.id === value ? "#fff" : "#dfe6ef",
          }}
        >
          {o.label}
        </FButton>
      ))}
    </Focusable>
  );
}

function BigButton({ children, onClick, disabled }: { children: any; onClick: () => void; disabled?: boolean }) {
  return (
    <FButton
      disabled={disabled}
      onClick={onClick}
      style={{
        width: "100%",
        marginTop: "12px",
        padding: "12px 0",
        borderRadius: "10px",
        background: disabled ? C.pill : C.accent,
        color: "#fff",
        fontSize: "15px",
        fontWeight: 800,
        textTransform: "uppercase",
        letterSpacing: "0.03em",
      }}
    >
      {children}
    </FButton>
  );
}

function FooterNote({ text, ok = true }: { text: string; ok?: boolean }) {
  if (!text) return null;
  return (
    <div style={{ display: "flex", gap: "6px", alignItems: "center", justifyContent: "center", marginTop: "8px", ...C.dim }}>
      {ok ? <Check color={C.ok} size={14} /> : <span style={{ color: C.warn }}>⚠</span>}
      <span>{text}</span>
    </div>
  );
}

const TABS = [
  { id: "game", label: "Гра" },
  { id: "fsr", label: "FSR 4" },
  { id: "mako", label: "MAKO" },
  { id: "more", label: "Ще" },
];
let lastTab = "game";
const tabListeners = new Set<(t: string) => void>();
function openTab(t: string) {
  lastTab = t;
  tabListeners.forEach((f) => f(t));
}

function TabBar({ tab, setTab }: { tab: string; setTab: (t: string) => void }) {
  return (
    <Focusable
      style={{ display: "flex", gap: "4px", padding: "4px", background: "rgba(255,255,255,0.05)", borderRadius: "12px" }}
      flow-children="horizontal"
    >
      {TABS.map((t) => (
        <FButton
          key={t.id}
          onClick={() => setTab(t.id)}
          style={{
            flex: 1,
            minWidth: 0,
            padding: "6px 2px",
            fontSize: "12px",
            fontWeight: 700,
            borderRadius: "9px",
            background: tab === t.id ? C.accent : "transparent",
            color: tab === t.id ? "#fff" : "#9aa7b8",
          }}
        >
          {t.label}
        </FButton>
      ))}
    </Focusable>
  );
}

// ------------------------------------------------------------------ вибрана гра (спільна для вкладок)

let lastSelected: number | null = null;
const selListeners = new Set<(id: number | null) => void>();
function selectGame(id: number | null) {
  lastSelected = id;
  selListeners.forEach((f) => f(id));
}
function useSelected(): number | null {
  const [id, setId] = useState<number | null>(lastSelected ?? runningAppId());
  useEffect(() => {
    selListeners.add(setId);
    return () => {
      selListeners.delete(setId);
    };
  }, []);
  return id;
}
const gameNames: Record<number, string> = {};

// memo: статус оновлюється кожні 1,5 с — випадний список від цього не перемальовується
const GamePicker = memo(function GamePicker() {
  const [games, setGames] = useState<Game[]>([]);
  const appid = useSelected();
  const running = runningAppId();
  useEffect(() => {
    listGames()
      .then((list) => {
        setGames(list);
        list.forEach((g) => (gameNames[g.appid] = g.name));
        if (lastSelected === null) selectGame(running ?? list[0]?.appid ?? null);
      })
      .catch(() => setGames([]));
  }, []);
  const opts = useMemo(() => {
    const lbl = (g: Game) => `${g.name}${g.enabled ? " · AutoFPS" : ""}`;
    const top: PickOpt<number>[] = [];
    if (running !== null) {
      const g = games.find((x) => x.appid === running);
      top.push({ data: running, label: g ? lbl(g) : `Поточна гра (${running})`, group: "Запущена" });
    }
    const recent = games
      .filter((g) => g.seen > 0 && g.appid !== running)
      .sort((a, b) => b.seen - a.seen)
      .slice(0, 5);
    recent.forEach((g) => top.push({ data: g.appid, label: lbl(g), group: "Нещодавні" }));
    const shown = new Set(top.map((o) => o.data));
    return [...top, ...games.filter((g) => !shown.has(g.appid)).map((g) => ({ data: g.appid, label: lbl(g), group: "Усі ігри" }))];
  }, [games, running]);
  return (
    <div style={{ margin: "6px 0" }}>
      <Select
        title="Вибери гру"
        options={opts}
        value={appid}
        placeholder={games.length ? "Вибери гру" : "Завантаження…"}
        onPick={(v) => selectGame(Number(v))}
      />
    </div>
  );
});

// ------------------------------------------------------------------ параметри запуску

const MAKO_RUN = "~/.local/bin/mako-run";
const hasMako = (o: string) => /mako-(?:run|launch)/.test(o);

function useLaunchOptions(appid: number | null) {
  const [opts, setOpts] = useState<string | null>(null);
  const seq = useRef(0);
  const reload = () => {
    if (appid === null) return;
    const n = ++seq.current;
    setOpts(null);
    readLaunchOptions(appid)
      .then((o) => n === seq.current && setOpts(o))
      .catch(() => n === seq.current && setOpts(""));
  };
  useEffect(reload, [appid]);
  return [opts, reload] as const;
}

async function writeOpts(appid: number, next: string): Promise<boolean> {
  const ok = await writeLaunchOptions(appid, next);
  if (!ok) toaster.toast({ title: "AutoFPS", body: "Steam не зберіг параметри запуску" });
  return ok;
}

/** AutoFPS у параметрах запуску (наявний лаунчер MAKO лишається першим). */
async function ensureAutofps(appid: number): Promise<boolean> {
  const cur = await readLaunchOptions(appid);
  if (hasWrapper(cur) && !isOldWrapper(cur)) return true;
  const ok = await writeOpts(appid, addWrapper(cur, ""));
  if (ok) await setGameEnabled(appid, true);
  return ok;
}

// ------------------------------------------------------------------ вкладка «Гра»

const FPS_MIN = 15;
function FpsSlider({ label, value, maxHz, vrr, onCommit }: { label: string; value: string; maxHz: number; vrr: boolean; onCommit: (m: string) => void }) {
  const span = maxHz - FPS_MIN + 1;
  const last = vrr ? span + 1 : span;
  const toPos = (m: string) => (m === "auto" ? 0 : m === "vrr" ? last : /^\d+$/.test(m) ? Math.max(1, Math.min(span, Number(m) - FPS_MIN + 1)) : 0);
  const toMode = (p: number) => (p <= 0 ? "auto" : vrr && p >= last ? "vrr" : String(Math.min(maxHz, FPS_MIN + p - 1)));
  const [pos, setPos] = useState(toPos(value));
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => setPos(toPos(value)), [value, maxHz, vrr]);
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);
  const mode = toMode(pos);
  const text = mode === "auto" ? "Авто" : mode === "vrr" ? "Без обмежень (VRR)" : `${mode} FPS`;
  return (
    <SliderField
      label={`${label}: ${text}`}
      description={mode === "auto" ? "Найвищий рівень, який гра тримає стабільно" : undefined}
      value={pos}
      min={0}
      max={last}
      step={1}
      onChange={(p: number) => {
        setPos(p);
        if (timer.current) clearTimeout(timer.current);
        timer.current = setTimeout(() => onCommit(toMode(p)), 450);
      }}
    />
  );
}

const TUNE_STATE: Record<string, string> = {
  tuning: "підбирається",
  done: "підібрано",
  cpu: "не впливає на FPS",
  off: "вимкнено",
  wait: "очікує",
  user: "твої налаштування",
};

const AUDIO_OPTS = [
  { data: 0, label: "Звичайний" },
  { data: 30, label: "Буфер 30 мс" },
  { data: 50, label: "Буфер 50 мс" },
  { data: 60, label: "Буфер 60 мс" },
  { data: 90, label: "Буфер 90 мс" },
];

function GameTab({ st, update }: { st: Status; update: (k: keyof Settings, v: unknown) => Promise<void> }) {
  const sel = useSelected();
  const running = st.appid ? Number(st.appid) : null;
  const appid = running ?? sel;
  const [opts, reloadOpts] = useLaunchOptions(appid);
  const [busy, setBusy] = useState(false);
  const [showSlider, setShowSlider] = useState(false);
  const [audio, setAudio] = useState<{ latency: number; known: boolean } | null>(null);
  const audioBusy = useRef(false);
  useEffect(() => {
    setAudio(null);
    if (appid !== null) audioState(appid).then(setAudio).catch(() => setAudio(null));
  }, [appid]);

  const s = st.settings;
  const ac = !!st.power?.ac;
  const key: keyof Settings = ac ? "ac_mode" : "bat_mode";
  const mode = !s[key] || s[key] === "same" ? s.mode : (s[key] as string);
  const t = st.tune;
  const enabled = opts === null ? null : hasWrapper(opts) && !isOldWrapper(opts);
  const dlo = !!opts && /\.dlo\/run/.test(opts);
  const fpsPills = [
    { id: "auto", label: "Авто" },
    { id: "30", label: "30" },
    { id: "40", label: "40" },
    { id: "60", label: "60" },
    ...(st.device.vrr ? [{ id: "vrr", label: "VRR" }] : []),
  ];

  const toggleAutofps = async (turnOn: boolean) => {
    if (appid === null) return;
    setBusy(true);
    try {
      const cur = await readLaunchOptions(appid);
      const ok = await writeOpts(appid, turnOn ? addWrapper(cur, "") : removeWrapper(cur));
      if (ok) {
        await setGameEnabled(appid, turnOn);
        toaster.toast({ title: "AutoFPS", body: turnOn ? "Увімкнено — діє з наступного запуску гри" : "Вимкнено для цієї гри" });
      }
    } finally {
      setBusy(false);
      reloadOpts();
    }
  };

  // одна кнопка: AutoFPS + MAKO (обидва лаунчери) + FSR 4 Lite
  const [combo, setCombo] = useState<{ fsr: boolean; fsrOk: boolean; why: string; ac?: boolean; auto?: boolean } | null>(null);
  useEffect(() => {
    setCombo(null);
    if (appid === null) return;
    hlxStatus(appid)
      .then((h) => setCombo({ fsr: !!h.game?.enabled, fsrOk: !!(h.game && h.game.route && !h.game.anticheat), why: h.game?.why ?? "", ac: !!h.game?.anticheat, auto: !!h.game?.preset_auto }))
      .catch(() => setCombo(null));
  }, [appid]);
  const makoOn = !!opts && /mako-(?:run|launch)/.test(opts);
  const makoRun = st.fg_launchers?.mako || "";        // бекенд перевіряє, що ~/.local/bin/mako-run існує
  const appidRef = useRef(appid);
  appidRef.current = appid;
  const comboShown = appid !== null && !dlo && !running && !!combo && ((!!makoRun && !makoOn) || (combo.fsrOk && !combo.fsr));
  const enableAll = async () => {
    if (appid === null) return;
    setBusy(true);
    const done: string[] = [];
    try {
      // 1) параметри запуску: mako-run (лише якщо MAKO встановлено) + autofps-launch
      let launcher = makoRun;
      if (launcher) {
        try {
          const lo = await makoCall<{ launch_option?: string }>("get_launch_option");
          const m = (lo?.launch_option ?? "").match(/^(\S*mako-run)\b/);
          if (m) launcher = m[1];                       // той самий запис, що ставить сам MAKO
        } catch {
          /* MAKO не відповів — шлях від бекенда */
        }
      } else {
        toaster.toast({ title: "AutoFPS", body: "MAKO не встановлено — вмикаю лише AutoFPS і FSR 4" });
      }
      const cur = await readLaunchOptions(appid);
      if (!(await writeOpts(appid, addWrapper(cur, launcher)))) {
        toaster.toast({ title: "AutoFPS", body: "Steam не зберіг параметри запуску — нічого не змінено, спробуй ще раз" });
        return;
      }
      await setGameEnabled(appid, true);
      if (launcher) {
        await setSetting("fg_tool", "mako");
        done.push("MAKO FG");
      } else done.push("AutoFPS");
      // 2) FSR 4 Lite
      if (combo?.fsrOk && !combo.fsr) {
        const r = await hlxEnable(appid);
        if (r.ok) done.push(`FSR 4 Lite (${r.route === "direct" ? "у грі вибери AMD FSR" : "у грі вибери DLSS або FSR"})`);
        else toaster.toast({ title: "AutoFPS · FSR 4", body: `Не вдалося: ${r.error}` });
      }
      toaster.toast({
        title: "AutoFPS: увімкнено",
        body: (done.length ? done.join(" + ") : "Нічого не змінено") +
          (combo && !combo.fsrOk && appid < 0x80000000
            ? combo.auto && !combo.fsr
              ? " + FSR 4 Lite (перевірений набір — ставиться у фоні, у грі буде DLSS)"
              : combo.ac
              ? ". FSR 4 тут — лише у вкладці FSR 4, на свій ризик (у грі античит)"
              : `. FSR 4 у цій грі недоступний: ${combo.why}`
            : "") + ". Діє з наступного запуску",
      });
      // не-Steam ярлик (Battle.net): MAKO бере профіль за appid ярлика; без власного — Default
      if (launcher && appid >= 0x80000000) {
        try {
          const pc = await makoProfileCheck(appid);
          const bn = (await listGames()).find((x) => x.appid === appid)?.launcher === "battlenet";
          // ярлик може прийти в MAKO як «гра 0» — тоді діє профіль Default
          const hint =
            pc.own && pc.fg === false
              ? `У профілі MAKO «${pc.name}» генерацію кадрів вимкнено — увімкни її у вкладці MAKO.`
              : pc.default_fg === false
                ? "У профілі MAKO Default генерацію кадрів вимкнено, а ярлик може отримати саме його — увімкни генерацію в Default (вкладка MAKO)."
                : "";
          if (hint || bn)
            toaster.toast({
              title: bn ? "AutoFPS: Battle.net" : "AutoFPS: MAKO",
              body: hint + (bn ? (hint ? " " : "") + "Перед грою закрий Battle.net повністю (меню → Вихід) — інакше MAKO не потрапить у гру" : ""),
            });
        } catch {
          /* MAKO не відповів — без підказки */
        }
      }
    } finally {
      setBusy(false);
      reloadOpts();
      const id = appid;
      if (id !== null)
        hlxStatus(id)
          .then((h) => {
            if (appidRef.current === id) setCombo((c) => (c ? { ...c, fsr: !!h.game?.enabled } : c));
          })
          .catch(() => null);
    }
  };

  // головна кнопка — те, що зараз найпотрібніше
  let action: { text: string; run: () => void } | null = null;
  if (appid !== null && !dlo && enabled === false) action = { text: "Увімкнути AutoFPS", run: () => toggleAutofps(true) };
  else if (running && st.phase === "waiting")
    action = {
      text: "▶ Почати підбір",
      run: async () => {
        await startTuning();
        toaster.toast({ title: "AutoFPS", body: "Підбір почався — грай як звичайно ~30 с" });
      },
    };
  else if (running && !["idle", "waiting"].includes(st.phase)) action = { text: "Переміряти FPS", run: () => reprobe() };

  const footer = dlo
    ? "Цією грою керує Decky Launch Options"
    : running
      ? st.message
      : enabled
        ? "Профіль збережено для цієї гри"
        : "";

  return (
    <PanelSection>
      <Label>Поточна гра</Label>
      <GameCard appid={appid} running={!!running} enabled={enabled} />
      {!running && <GamePicker />}
      <ProfileCard st={st} />

      <Label>Ліміт FPS {ac ? "· від зарядки" : "· від батареї"}</Label>
      {s.stable_mode && mode === "vrr" && <Note>Стабільно й економно: замість VRR — рівний ліміт «Авто» й економне живлення</Note>}
      <Pills
        options={[...fpsPills, { id: "custom", label: fpsPills.some((p) => p.id === mode) ? "…" : mode }]}
        value={fpsPills.some((p) => p.id === mode) ? mode : "custom"}
        onPick={(m) => (m === "custom" ? setShowSlider(!showSlider) : update(key, m))}
      />
      {(showSlider || !fpsPills.some((p) => p.id === mode)) && (
        <PanelSectionRow>
          <FpsSlider label="Точний ліміт" value={mode} maxHz={st.device.max_hz} vrr={!!st.device.vrr} onCommit={(m) => update(key, m)} />
        </PanelSectionRow>
      )}

      {comboShown && (
        <BigButton onClick={enableAll} disabled={busy}>
          {busy ? "Вмикаю…" : combo.fsrOk && !combo.fsr ? (makoRun ? "FSR 4 + MAKO FG" : "Увімкнути FSR 4") : "Увімкнути з MAKO FG"}
        </BigButton>
      )}
      {appid !== null && combo && (
        <Note>
          {[enabled ? "✓ AutoFPS" : "AutoFPS ✗", makoOn ? "✓ MAKO FG" : "MAKO ✗", combo.fsr ? "✓ FSR 4 Lite" : combo.fsrOk ? "FSR 4 ✗" : "FSR 4 недоступний"].join(" · ")}
        </Note>
      )}
      {action && <BigButton onClick={action.run} disabled={busy}>{action.text}</BigButton>}
      <FooterNote text={footer} ok={!dlo} />
      {t && s.autotune && (
        <Note>
          Графіка: {[TUNE_STATE[t.state] ?? t.state, t.bound === "cpu" ? "упор у процесор" : t.bound === "gpu" ? "упор у відеокарту" : "", t.summary]
            .filter(Boolean)
            .join(" · ")}
        </Note>
      )}
      <AdviceCard appid={appid} running={!!running} />

      {appid !== null && (
        <MoreBlock id="game" title="Додатково для гри">
          {running && <ScalingSection />}
          {audio && (
            <>
              <Label>Звук у грі</Label>
              <Pills
                small
                options={(AUDIO_OPTS.some((o) => o.data === audio.latency) ? AUDIO_OPTS : [...AUDIO_OPTS, { data: audio.latency, label: `${audio.latency} мс` }]).map((o) => ({
                  id: String(o.data),
                  label: o.data ? `${o.data}\u00a0мс` : "Звич.",
                }))}
                value={String(audio.latency)}
                onPick={async (id) => {
                  if (audioBusy.current) return;
                  audioBusy.current = true;
                  const ms = Number(id);
                  try {
                    const r = await setAudioLatency(appid, ms);
                    if (r.ok) setAudio({ ...audio, latency: ms });
                    toaster.toast({
                      title: "AutoFPS",
                      body: !r.ok ? `Не вдалося: ${r.error}` : ms ? `Буфер звуку ${ms} мс — з наступного запуску гри` : "Звук без змін",
                    });
                  } catch (e) {
                    toaster.toast({ title: "AutoFPS", body: `Не вдалося: ${String(e)}` });
                  } finally {
                    audioBusy.current = false;
                  }
                }}
              />
              <Note>Тріщить звук (напр. при стрільбі)? Більший буфер прибирає тріск ціною невеликої затримки{audio.known ? ". Для цієї гри — увімкнено за замовчуванням" : ""}</Note>
            </>
          )}
          <Note>Чиста картинка, UE5 твік і пропуск заставок — для всіх ігор у «Ще» → «Графіка ігор»</Note>
          {enabled && (
            <FButton
              onClick={() => toggleAutofps(false)}
              disabled={busy}
              style={{ marginTop: "8px", width: "100%", padding: "6px 0", background: "transparent", color: "#9aa7b8", fontSize: "12px" }}
            >
              Вимкнути AutoFPS у цій грі
            </FButton>
          )}
        </MoreBlock>
      )}
    </PanelSection>
  );
}

// ------------------------------------------------------------------ вкладка «FSR 4» (HLX FSR 4 Lite)

function FsrTab() {
  const appid = useSelected();
  const [st, setSt] = useState<HlxStatus | null>(null);
  const [busy, setBusy] = useState("");
  const seq = useRef(0);
  const load = () => {
    const n = ++seq.current;
    setSt(null);
    hlxStatus(appid)
      .then((r) => n === seq.current && setSt(r))
      .catch(() => n === seq.current && setSt(null));
  };
  useEffect(load, [appid]);
  const g = st?.game;
  const [armed, setArmed] = useState(false);
  const armT = useRef<number | undefined>(undefined);
  useEffect(() => {
    setArmed(false);                                   // інша гра — підтвердження наново
    window.clearTimeout(armT.current);
  }, [appid]);

  const enable = async (risk = false) => {
    if (appid === null) return;
    setBusy(st?.installed ? "Встановлюю в гру…" : "Завантажую HLX FSR 4 Lite (~300 МБ)…");
    try {
      if (!(await ensureAutofps(appid))) return;
      const r = await hlxEnable(appid, risk);
      if (!r.ok) throw new Error(r.error);
      toaster.toast({
        title: "AutoFPS · FSR 4 Lite увімкнено",
        body:
          (r.route === "direct" ? "У грі вибери AMD FSR (будь-який режим)" : "У грі вибери DLSS (або FSR)") +
          (r.ref ? ". REFramework встановлено разом" : "") + ". Діє з наступного запуску",
      });
    } catch (e) {
      toaster.toast({ title: "AutoFPS · FSR 4", body: `Не вдалося: ${e instanceof Error ? e.message : String(e)}` });
    } finally {
      setBusy("");
      load();
    }
  };
  const disable = async () => {
    if (appid === null) return;
    setBusy("Прибираю з гри…");
    const r = g?.enabled ? await hlxDisable(appid) : await optiDisable(appid);
    toaster.toast({ title: "AutoFPS", body: r.ok ? "FSR 4 прибрано, оригінальні файли гри повернуто" : `Не вдалося: ${r.error}` });
    setBusy("");
    load();
  };

  let title = "Перевіряю гру…";
  let desc = "";
  let canEnable = false;
  let risky = false;
  if (g) {
    if (g.enabled) {
      title = `FSR 4 Lite увімкнено${g.ref ? " + REFramework" : ""}`;
      desc =
        (g.route === "direct"
          ? "Замість FSR 3.1 гри. У грі вибери AMD FSR."
          : g.vk
            ? "Vulkan-гра: міст OptiScaler Vulkan→DX12 (експеримент, коштує трохи FPS). У грі вибери FSR 3.1 або XeSS."
            : "Через OptiScaler HelixSR. У грі вибери DLSS (або FSR).") +
        (g.verdict ? (g.verdict.ok ? `\n✓ Працює: ${g.verdict.detail}` : `\n⚠ ${g.verdict.detail}`) : "\nПеревірка — після першої гри") +
        (g.error ? `\n⚠ ${g.error}` : "") +
        (g.anticheat ? `\n⚠ Античит (${g.anticheat}) — увімкнено на твій ризик. Перед мережевою грою краще вимкни` : "");
    } else if (g.busy) {
      title = "Зачекай";
      desc = `${g.busy} — FSR 4 можна буде ввімкнути після цього`;
    } else if (g.anticheat && g.route) {
      canEnable = true;
      risky = true;
      title = `⚠ Античит: ${g.anticheat}`;
      desc = /онлайн/i.test(String(g.anticheat)) ?
        "Онлайн-гра: клієнтського античиту немає, але правила розробника забороняють змінювати файли гри — " +
        "за це можуть пізніше дати попередження або бан акаунта. FSR 4 Lite підміняє бібліотеку апскейлера гри. " +
        "Лише на свій ризик; вимкнути можна будь-коли (оригінальні файли повертаються)." +
        (g.error ? `\n⚠ ${g.error}` : "") :
        "Підміна бібліотек гри може закрити доступ до онлайну або дати бан акаунта. Офлайн / одиночна гра — зазвичай без наслідків, " +
        "але гарантій немає. Лише на свій ризик; вимкнути можна будь-коли (оригінальні файли повертаються). " +
        "Якщо античит не пустить гру, AutoFPS сам прибере FSR 4 після виходу." +
        (g.error ? `\n⚠ ${g.error}` : "");
    } else if (g.helixsr && !g.anticheat) {
      canEnable = true;
      title = "Тут FSR від HelixSR";
      desc = "AutoFPS поверне оригінальні файли гри й поставить свій HLX FSR 4 Lite (з оновленнями й відкатом).";
    } else if (g.anticheat || (!g.route && g.why)) {
      title = g.anticheat ? "Недоступно: античит" : "FSR 4 Lite недоступний";
      desc = g.why;
    } else {
      canEnable = !!g.route;
      title = g.capcom && g.route === "direct" ? "Capcom: FSR 3.1 → FSR 4 Lite + REFramework" : "FSR 4 Lite вимкнено";
      desc =
        g.route === "direct"
          ? "У грі є власний FSR 3.1 — його бібліотеку буде замінено на HLX FSR 4 Lite (оригінал зберігається)." +
            (g.ref ? " Для Capcom (RE Engine) разом ставиться REFramework — без нього гра падає." : "")
          : g.vk
            ? "Гра на Vulkan: FSR 4 Lite — через міст OptiScaler HelixSR Vulkan→DX12 (експеримент: коштує трохи FPS, порівняй з FSR 3.1 гри). Якщо гра не запуститься — вимкни FSR 4 тут"
            : "У грі є DLSS/XeSS — буде OptiScaler зі збіркою HelixSR, HLX FSR 4 Lite замість DLSS.";
      if (g.old_opti) desc += "\nСтарий FSR 4 / OptiScaler від AutoFPS у цій грі буде замінено.";
    }
  }

  const ver = st?.installed ? `HLX FSR 4 Lite ${st.installed}` : "HLX FSR 4 Lite ще не завантажено";
  return (
    <>
      <PanelSection>
        <GamePicker />
        <div style={C.card}>
          <div style={{ fontSize: "13px", fontWeight: 600 }}>{appid === null ? "Вибери гру" : title}</div>
          {appid !== null && <div style={{ ...C.dim, whiteSpace: "pre-line" }}>{desc}</div>}
        </div>
        {appid !== null && g && (g.enabled || (canEnable && g.route)) && (
          <PanelSectionRow>
            <ActionButton
              danger={g.enabled || risky}
              disabled={!!busy}
              onClick={
                g.enabled
                  ? disable
                  : risky && !armed
                    ? () => {
                        setArmed(true);                                  // перше натискання — лише підтвердження
                        window.clearTimeout(armT.current);
                        armT.current = window.setTimeout(() => setArmed(false), 8000);
                      }
                    : () => {
                        setArmed(false);
                        enable(risky);
                      }
              }
            >
              {busy ||
                (g.enabled
                  ? "Вимкнути FSR 4 у цій грі"
                  : risky
                    ? armed
                      ? "⚠ Точно? Натисни ще раз — на свій ризик"
                      : "⚠ Увімкнути FSR 4 Lite на свій ризик"
                    : g.ref && g.route === "direct"
                      ? "Встановити FSR 4 Lite + REFramework"
                      : "Увімкнути FSR 4 Lite")}
            </ActionButton>
          </PanelSectionRow>
        )}
        {appid !== null && g && g.enabled && g.route === "scaler" && (
          <PanelSectionRow>
            <AToggle
              label={(g.ratio ?? 0) > 0 && g.ratio !== 2 ? `Рендер ${Math.round(100 / (g.ratio ?? 1))} % (підбирає AutoFPS)` : "Більше FPS: рендер 50 %"}
              description="Гра рендерить удвічі менше пікселів, FSR 4 Lite добудовує до повної роздільності. Для ігор, де графіка вже на мінімумі. Діє з наступного запуску"
              checked={(g.ratio ?? 0) > 0}
              disabled={!!busy}
              onChange={async (v: boolean) => {
                const r = await hlxSetRatio(appid, v ? 2.0 : 0);
                toaster.toast({ title: "AutoFPS", body: r.ok ? (v ? "Рендер 50 % — з наступного запуску" : "Рендер як вибрала гра") : `Не вдалося: ${r.error}` });
                load();
              }}
            />
          </PanelSectionRow>
        )}
        {appid !== null && g && g.enabled && g.route === "scaler" && (
          <PanelSectionRow>
            <AToggle
              label="Менша затримка (обмежувач OptiScaler)"
              description={
                "Експеримент: ліміт кадрів тримає OptiScaler на початку кадру (як NVIDIA Reflex), а не MangoHud у кінці — керування відгукується швидше. " +
                (g.ll_base ? `Ліміт цього запуску: ${g.ll_base} FPS гри. ` : "Потрібен фіксований ліміт FPS (не «Авто» / VRR). ") +
                "Діє з наступного запуску; якщо гра без Reflex — без виграшу, вимкни"
              }
              checked={!!g.ll}
              disabled={!!busy}
              onChange={async (v: boolean) => {
                const r = await hlxSetLl(appid, v);
                toaster.toast({ title: "AutoFPS", body: r.ok ? (v ? `Обмежувач OptiScaler — з наступного запуску${r.base ? ` (${r.base} FPS)` : " (постав фіксований ліміт FPS)"}` : "Обмежувач OptiScaler вимкнено") : `Не вдалося: ${r.error}` });
                load();
              }}
            />
          </PanelSectionRow>
        )}
        {appid !== null && g && !g.enabled && g.old_opti && !canEnable && (
          <PanelSectionRow>
            <ActionButton danger disabled={!!busy} onClick={disable}>{busy || "Прибрати старий OptiScaler AutoFPS"}</ActionButton>
          </PanelSectionRow>
        )}
      </PanelSection>
      <PanelSection title="Версія">
        <div style={C.card}>
          <div style={{ fontSize: "13px" }}>{ver}</div>
          <div style={C.dim}>
            {st?.update && st.latest ? `Доступна ${st.latest}${st.verified ? "" : " (ще не перевірена AutoFPS)"}` : st?.latest ? "Актуальна версія" : st?.check_error ? `Перевірка: ${st.check_error}` : "FSR 4.1.2 Lite (INT8) від HelixSR для RDNA2/3"}
          </div>
        </div>
        {st?.update && (
          <PanelSectionRow>
            <ActionButton
              disabled={!!busy}
              onClick={async () => {
                setBusy("Завантажую оновлення (~300 МБ)…");
                const r = await hlxUpdate();
                toaster.toast({ title: "AutoFPS", body: r.ok ? `HLX FSR 4 Lite ${r.version}: ігри оновляться при наступному запуску` : `Не вдалося: ${r.error}` });
                setBusy("");
                load();
              }}
            >
              {busy || `Оновити до ${st.latest}`}
            </ActionButton>
          </PanelSectionRow>
        )}
      </PanelSection>
    </>
  );
}

// ------------------------------------------------------------------ вкладка «MAKO»

type MakoCfg = Record<string, any>;
type MakoProfileResp = { success: boolean; config: MakoCfg; separate_power_modes?: boolean; power_mode?: string; error?: string };
type MakoInstall = { installed: boolean; installed_engine_version?: string; expected_engine_version?: string; engine_update_required?: boolean };

const FG_MODES = [
  { data: "quality", short: "Якість", label: "Якість — найменше артефактів, найважча модель" },
  { data: "balanced", short: "Баланс", label: "Баланс якості й навантаження" },
  { data: "performance", short: "Швидко", label: "Продуктивність — легша модель, менше навантаження" },
  { data: "extra-performance", short: "Макс.", label: "Макс. продуктивність — найлегша модель" },
];

// ------------------------------------------------------------------ MAKO: усі налаштування профілю

/** Текстове поле: редагується локально, у MAKO пишеться після редагування (не на кожну літеру). */
function MakoText({ label, description, value, onCommit }: { label: string; description: string; value: string; onCommit: (v: string) => void }) {
  const [v, setV] = useState(value);
  useEffect(() => setV(value), [value]);
  const commit = () => {
    if (v.trim() !== value.trim()) onCommit(v.trim());
  };
  return (
    <PanelSectionRow>
      <TextField label={label} description={description} value={v} onChange={(e: any) => setV(e?.target?.value ?? "")} onBlur={commit} />
    </PanelSectionRow>
  );
}

const MAKO_GROUPS = [
  { id: "fg", label: "Генерація" },
  { id: "scale", label: "Масштаб" },
  { id: "perf", label: "Швидкодія" },
  { id: "view", label: "Оверлей" },
  { id: "compat", label: "Сумісність" },
  { id: "shaders", label: "Шейдери" },
  { id: "more", label: "Інше" },
];
const VKB_EFFECTS: [string, string][] = [
  ["hdr_look", "HDR-вигляд"], ["clarity", "Чіткість"], ["levels_plus", "Рівні"], ["vibrance", "Насиченість"],
  ["colourfulness", "Барвистість"], ["curves", "Криві"], ["deband", "Без смуг"], ["technicolor2", "Technicolor 2"],
  ["dpx", "DPX"], ["bleach_bypass", "Bleach"], ["noir", "Нуар"], ["technicolor", "Technicolor"],
  ["monochrome", "Ч/Б"], ["sepia", "Сепія"], ["film_grain", "Зерно"], ["vignette", "Віньєтка"],
  ["cartoon", "Мультяшний"], ["nostalgia", "Ностальгія"], ["chromatic_aberration", "Аберація"], ["crop_stretch", "Обрізка"],
];
const R = " ↻";                                            // діє після перезапуску гри
let makoGroup = "fg";

function MakoSettings({
  cfg, resp, profile, profLabel, editMode, setEditMode, set, slide, reload,
}: {
  cfg: MakoCfg; resp: MakoProfileResp; profile: string; profLabel: string; editMode: string;
  setEditMode: (m: string) => void; set: (c: MakoCfg) => Promise<void>; slide: (c: MakoCfg) => void; reload: () => void;
}) {
  const [group, setGroupState] = useState(makoGroup);
  const setGroup = (g: string) => {
    makoGroup = g;
    setGroupState(g);
  };
  const T = (key: string, label: string, description?: string, o: { invert?: boolean; patch?: (v: boolean) => MakoCfg; disabled?: boolean } = {}) => (
    <PanelSectionRow>
      <AToggle
        label={label}
        description={description}
        checked={o.invert ? !cfg[key] : !!cfg[key]}
        disabled={o.disabled}
        onChange={(v: boolean) => set(o.patch ? o.patch(v) : { [key]: o.invert ? !v : v })}
      />
    </PanelSectionRow>
  );
  const S = (key: string, label: string, min: number, max: number, step: number, o: { fmt?: (v: number) => string; disabled?: boolean; round?: number; patch?: (v: number) => MakoCfg; description?: string } = {}) => {
    const v = Number(cfg[key] ?? min);
    return (
      <PanelSectionRow>
        <SliderField
          label={`${label}: ${o.fmt ? o.fmt(v) : v}`}
          description={o.description}
          value={v}
          min={min}
          max={max}
          step={step}
          disabled={o.disabled}
          onChange={(x: number) => {
            const val = o.round !== undefined ? Number(x.toFixed(o.round)) : x;
            slide(o.patch ? o.patch(val) : { [key]: val });
          }}
        />
      </PanelSectionRow>
    );
  };
  const TX = (key: string, label: string, description: string) => <MakoText key={`${profile}:${key}`} label={label} description={description} value={String(cfg[key] ?? "")} onCommit={(v) => set({ [key]: v })} />;
  const P = (label: string, options: { id: string; label: string }[], value: string, onPick: (v: string) => void, small = true) => (
    <>
      <div style={{ ...C.dim, margin: "8px 0 4px" }}>{label}</div>
      <Pills small={small} options={options} value={value} onPick={onPick} />
    </>
  );
  const prov = cfg.frame_generation_provisioned !== false;
  const mako = cfg.frame_generation_model === "mako-fg";
  const ultra = !!cfg.ultra_performance;
  const fractional = !!cfg.adaptive && cfg.adaptive_auto_base_fps_cap === false;
  const multPills = (key: string) => [
    { id: "0", label: "Пауза" }, { id: "2", label: "×2" }, { id: "3", label: "×3" }, { id: "4", label: "×4" }, { id: "5", label: "×5" },
  ].map((o) => ({ ...o, key }));
  const layer = String(cfg.external_vulkan_layer ?? "");
  const effects = String(cfg.vkbasalt_shader ?? "none") === "none" ? [] : String(cfg.vkbasalt_shader).split(":").filter(Boolean);
  const toggleEffect = (id: string) => {
    const next = effects.includes(id) ? effects.filter((e) => e !== id) : [...effects, id];
    set({ vkbasalt_shader: next.length ? next.join(":") : "none" });
  };
  const mode = resp.power_mode ?? "shared";

  return (
    <PanelSection title={`Налаштування MAKO · ${profLabel}`}>
      {(
        <PanelSectionRow>
          <AToggle
            label="Окремо: консоль і док"
            description="Свої налаштування від батареї й від зарядки — MAKO перемикає сам"
            checked={!!resp.separate_power_modes}
            onChange={async (v: boolean) => {
              try {
                const r = await makoCall<{ success: boolean; error?: string }>("set_profile_power_modes", profile, v);
                if (!r?.success) throw new Error(r?.error ?? "");
              } catch (e) {
                toaster.toast({ title: "MAKO", body: `Не вдалося: ${String(e)}` });
              }
              setEditMode("");
              reload();
            }}
          />
        </PanelSectionRow>
      )}
      {resp.separate_power_modes &&
        P("Редагую", [
          { id: "handheld", label: "Консоль (батарея)" },
          { id: "docked", label: "Док (зарядка)" },
        ], editMode || (mode === "docked" ? "docked" : "handheld"), (v) => setEditMode(v), false)}
      <div style={{ height: "6px" }} />
      <Pills small options={MAKO_GROUPS.slice(0, 4).map((g) => ({ id: g.id, label: g.label }))} value={group} onPick={setGroup} />
      <div style={{ height: "6px" }} />
      <Pills small options={MAKO_GROUPS.slice(4).map((g) => ({ id: g.id, label: g.label }))} value={group} onPick={setGroup} />

      {group === "fg" && (
        <>
          {T("frame_generation_provisioned", "Генерація кадрів" + R, "Завантажувати генерацію при запуску гри. Вимкни, якщо потрібні лише масштабування чи шейдери")}
          {prov && (
            <>
              {P("Модель", [
                { id: "mako", label: "MAKO FG" },
                ...(ultra ? [] : [{ id: "lsq", label: "LSFG якість" }]),
                { id: "lsp", label: "LSFG швидко" },
              ], mako ? "mako" : cfg.performance_mode ? "lsp" : "lsq", (v) =>
                set(v === "mako" ? { frame_generation_model: "mako-fg" } : { frame_generation_model: "lossless-scaling", performance_mode: v === "lsp" }))}
              {mako &&
                P("Режим MAKO FG", FG_MODES.filter((m) => !ultra || !["quality", "balanced"].includes(m.data)).map((m) => ({ id: m.data, label: m.short })),
                  String(cfg.mako_fg_mode ?? ""), (v) => set({ mako_fg_mode: v }))}
              {T("adaptive", "Адаптивна генерація", "Генерує стільки кадрів, скільки треба до цільового FPS")}
              {cfg.adaptive ? (
                <>
                  {T("adaptive_auto_base_fps_cap", "Дробовий адаптивний", "Ліміт справжніх кадрів — частка від цілі (вимкнено — «стабільна база»: старт з половини цілі)", {
                    invert: true,
                    patch: (v) => (v ? { adaptive: true, adaptive_auto_base_fps_cap: false, dynamic_cadence_recovery: false } : { adaptive_auto_base_fps_cap: true, dynamic_cadence_recovery: false }),
                  })}
                  {fractional &&
                    P("Пріоритет справжніх кадрів", [
                      { id: "auto", label: "Авто" }, { id: "low", label: "Низ." }, { id: "medium", label: "Сер." }, { id: "high", label: "Вис." }, { id: "very-high", label: "Макс." },
                    ], String(cfg.adaptive_fractional_real_frame_priority ?? "auto"), (v) => set({ adaptive_fractional_real_frame_priority: v, dynamic_cadence_recovery: false }))}
                  {T("adaptive_target_refresh_rate", "Ціль = частота екрана")}
                  {S("target_fps", "Ціль", 30, 240, 1, { fmt: (v) => `${v} FPS`, disabled: !!cfg.adaptive_target_refresh_rate })}
                  {P("Макс. множник", multPills("adaptive_max_multiplier"), cfg.frame_generation_enabled === false ? "0" : String(cfg.adaptive_max_multiplier ?? 3), (v) =>
                    set(v === "0" ? { frame_generation_enabled: false } : { frame_generation_enabled: true, adaptive_max_multiplier: Number(v) }))}
                </>
              ) : (
                P("Множник", multPills("multiplier"), cfg.frame_generation_enabled === false ? "0" : String(cfg.multiplier ?? 2), (v) =>
                  set(v === "0" ? { frame_generation_enabled: false } : { frame_generation_enabled: true, multiplier: Number(v) }))
              )}
              {T("adaptive_stable_cadence", "Рівний ритм кадрів")}
              {P("VRR у грі", [
                { id: "follow-steam", label: "Як у Steam" }, { id: "on", label: "Увімк." }, { id: "off", label: "Вимк." },
              ], String(cfg.gamescope_vrr_mode ?? "follow-steam"), (v) => set({ gamescope_vrr_mode: v }), false)}
              <Note>AutoFPS сам тримає ліміт справжніх кадрів гри — «Ліміт справжніх кадрів» у вкладці «Інше» лиши вимкненим</Note>
            </>
          )}
        </>
      )}

      {group === "scale" && (
        <>
          {T("scaling_enabled", "Масштабування MAKO (експеримент)" + R, "MAKO добудовує картинку з нижчої роздільності")}
          {cfg.scaling_enabled && (
            <>
              {P("Метод", [
                { id: "native", label: "Без" }, { id: "mako", label: "MAKO" }, { id: "ls1", label: "LS1" }, { id: "ls1-performance", label: "LS1 швидко" },
              ], ultra ? "mako" : String(cfg.scaling_method ?? "mako"), (v) => (ultra ? undefined : set({ scaling_method: v })))}
              {ultra && <Note>Ультра-швидкодія: метод — MAKO</Note>}
              {T("scaling_supersampling", "Суперсемплінг", "Дозволити вище за ліміт виводу gamescope (якість)")}
              {S("scaling_factor", "Коефіцієнт", 1, 2, 0.1, { round: 1, fmt: (v) => `×${v.toFixed(1)}` })}
              {(ultra ? "mako" : cfg.scaling_method) !== "native" && S("scaling_sharpness", "Різкість", 0, 1, 0.01, { round: 2, fmt: (v) => v.toFixed(2) })}
            </>
          )}
        </>
      )}

      {group === "perf" && (
        <>
          {T("anti_lag", "Anti-Lag (експеримент)" + R, "Менша затримка вводу в DXVK / VKD3D")}
          {T("disable_steam_overlay", "Вимкнути оверлей Steam" + R)}
          {T("ultra_performance", "Ультра-швидкодія" + R, "Найменше навантаження: легша модель і нижча роздільність руху", {
            patch: (v) => ({ ultra_performance: v, flow_scale: v ? (mako ? 0.6 : 0.7) : 0.8, performance_mode: v }),
          })}
          {S("flow_scale", "Роздільність руху (flow scale)", 0.25, 1, 0.05, { round: 2, fmt: (v) => v.toFixed(2), disabled: ultra, description: "Менше — швидше, але більше артефактів" })}
          {P("Запас GPU", [
            { id: "0", label: "Вимк." }, { id: "5", label: "5 %" }, { id: "10", label: "10 %" }, { id: "15", label: "15 %" }, { id: "20", label: "20 %" },
          ], String(cfg.gpu_headroom_percent ?? 0), (v) => set(v === "0" ? { gpu_headroom_percent: 0 } : { gpu_headroom_percent: Number(v), dynamic_cadence_recovery: false }))}
          {T("allow_fp16", "FP16" + R, "Швидша точність обчислень (для всіх профілів). Вимкни, якщо є артефакти")}
        </>
      )}

      {group === "view" && (
        <>
          {T("overlay", "Оверлей MAKO", "FPS і метрики генерації поверх гри")}
          {cfg.overlay && (
            <>
              {P("Вигляд", [{ id: "rectangle", label: "Блок" }, { id: "bar", label: "Смуга" }, { id: "fps-only", label: "Лише FPS" }],
                String(cfg.overlay_style ?? "rectangle"), (v) => set({ overlay_style: v }), false)}
              {cfg.overlay_style === "bar"
                ? P("Край", [{ id: "top", label: "Зверху" }, { id: "bottom", label: "Знизу" }], String(cfg.overlay_bar_position ?? "top"), (v) => set({ overlay_bar_position: v }), false)
                : (
                  <>
                    <div style={{ ...C.dim, margin: "8px 0 4px" }}>Місце</div>
                    <Select
                      title="Місце оверлею"
                      options={[
                        ["top-left", "Вгорі ліворуч"], ["top-center", "Вгорі по центру"], ["top-right", "Вгорі праворуч"], ["center", "По центру"],
                        ["bottom-left", "Внизу ліворуч"], ["bottom-center", "Внизу по центру"], ["bottom-right", "Внизу праворуч"],
                      ].map(([data, label]) => ({ data, label }))}
                      value={String(cfg.overlay_position ?? "top-left")}
                      placeholder="Вгорі ліворуч"
                      onPick={(v) => set({ overlay_position: v })}
                    />
                  </>
                )}
              {P("Розмір", [{ id: "small", label: "Малий" }, { id: "medium", label: "Середній" }, { id: "large", label: "Великий" }],
                String(cfg.overlay_size ?? "medium"), (v) => set({ overlay_size: v }), false)}
              {S("overlay_opacity", "Непрозорість", 10, 100, 5, { fmt: (v) => `${v} %` })}
            </>
          )}
        </>
      )}

      {group === "compat" && (
        <>
          {T("disable_hdr_exposure", "HDR (експеримент)" + R, "Для зовнішніх HDR-екранів", { invert: true })}
          {cfg.disable_hdr_exposure === false &&
            P("Якість HDR", [{ id: "quality", label: "Якість" }, { id: "balanced", label: "Баланс" }, { id: "performance", label: "Швидко" }],
              String(cfg.hdr_quality ?? "performance"), (v) => set({ hdr_quality: v }), false)}
          {T("dynamic_cadence_recovery", "Відновлення ритму", "Для ігор, що самі перемикають свій FPS. Вимикає дробовий режим, ліміт справжніх кадрів і запас GPU", {
            patch: (v) => (v ? { dynamic_cadence_recovery: true, adaptive_auto_base_fps_cap: false, adaptive_fractional_real_frame_priority: "auto", base_fps_cap: 0, gpu_headroom_percent: 0 } : { dynamic_cadence_recovery: false }),
          })}
          {cfg.dynamic_cadence_recovery &&
            P("Інтервал перевірки", ["0.25", "0.5", "1", "2", "3"].map((x) => ({ id: x, label: `${x} с` })),
              String(Number(cfg.dynamic_cadence_probe_interval_seconds ?? 2)), (v) => set({ dynamic_cadence_probe_interval_seconds: Number(v) }))}
          {T("gamescope_wsi_compatibility", "Шар Gamescope WSI" + R)}
          {T("swapchain_image_count_compatibility", "Мінімум буферів гри" + R, "Зберегти кількість swapchain-зображень, яку просить гра")}
          {T("mailbox_presentation_compatibility", "Показ через MAILBOX" + R, "Замість FIFO — для ігор з ривками показу")}
          {T("disable_steamdeck_mode", "Вимкнути режим Steam Deck" + R, "AutoFPS має такий самий перемикач у «Ще» — досить одного")}
          {T("enable_zink", "Zink для OpenGL-ігор" + R)}
          {cfg.enable_zink && T("zink_gamescope_composition", "Композиція Gamescope для Zink" + R)}
          {T("force_alsa_audio", "Звук через ALSA" + R, "Для ігор з проблемним звуком")}
        </>
      )}

      {group === "shaders" && (
        <>
          {(
            <PanelSectionRow>
              <AToggle
                label={"Шейдери vkBasalt" + R}
                description="Ефекти поверх гри (різкість, кольори, згладжування). Вимикає MangoHud від MAKO"
                checked={layer === "vkbasalt"}
                onChange={(v: boolean) => set({ external_vulkan_layer: v ? "vkbasalt" : "" })}
              />
            </PanelSectionRow>
          )}
          {layer === "vkbasalt" && (
            <>
              <div style={{ ...C.dim, margin: "8px 0 4px" }}>Ефекти (порядок — як вмикаєш){effects.length ? `: ${effects.length}` : ""}</div>
              <Focusable style={{ display: "flex", flexWrap: "wrap", gap: "6px" }}>
                {VKB_EFFECTS.map(([id, label]) => {
                  const i = effects.indexOf(id);
                  return (
                    <FButton
                      key={id}
                      onClick={() => toggleEffect(id)}
                      style={{
                        flex: "1 1 30%", minWidth: 0, padding: "6px 2px", borderRadius: "10px", fontSize: "12px", fontWeight: 700,
                        background: i >= 0 ? C.accent : C.pill, color: i >= 0 ? "#fff" : "#dfe6ef",
                      }}
                    >
                      {i >= 0 ? `${i + 1}. ` : ""}{label}
                    </FButton>
                  );
                })}
              </Focusable>
              {effects.filter((e) => e.startsWith("custom/")).length > 0 && <Note>Власні: {effects.filter((e) => e.startsWith("custom/")).join(", ")}</Note>}
              {P("Різкість", [{ id: "none", label: "Немає" }, { id: "cas", label: "CAS" }, { id: "dls", label: "DLS" }],
                String(cfg.vkbasalt_sharpening ?? "cas"), (v) => set({ vkbasalt_sharpening: v }), false)}
              {cfg.vkbasalt_sharpening !== "none" && S("vkbasalt_sharpness", "Сила різкості", 0, 1, 0.01, { round: 2, fmt: (v) => v.toFixed(2) })}
              {cfg.vkbasalt_sharpening === "dls" && S("vkbasalt_dls_denoise", "Шумозаглушення DLS", 0, 1, 0.01, { round: 2, fmt: (v) => v.toFixed(2) })}
              {P("Згладжування", [{ id: "none", label: "Немає" }, { id: "fxaa", label: "FXAA" }, { id: "smaa", label: "SMAA" }],
                String(cfg.vkbasalt_antialiasing ?? "none"), (v) => set({ vkbasalt_antialiasing: v }), false)}
              <Note>Тонкі параметри окремих ефектів і власні шейдери — у плагіні MAKO («Customize shaders»)</Note>
            </>
          )}
        </>
      )}

      {group === "more" && (
        <>
          {S("base_fps_cap", "Ліміт справжніх кадрів", 0, 120, 1, {
            fmt: (v) => (v ? `${v} FPS` : "вимк."),
            disabled: cfg.frame_generation_enabled === false || (cfg.adaptive && cfg.adaptive_auto_base_fps_cap !== false) || fractional,
            patch: (v) => ({ base_fps_cap: v, adaptive_fractional_real_frame_priority: "auto", dynamic_cadence_recovery: false }),
            description: "З AutoFPS лиши вимкненим — ліміт тримає AutoFPS",
          })}
          {T("frame_generation_refresh_threshold", "Пауза генерації на низькій частоті", "Не генерувати, коли частота екрана нижча за поріг", {
            patch: (v) => ({ frame_generation_refresh_threshold: v ? 60 : 0 }),
          })}
          {Number(cfg.frame_generation_refresh_threshold ?? 0) > 0 && S("frame_generation_refresh_threshold", "Поріг", 30, 240, 1, { fmt: (v) => `${v} Гц` })}
          <PanelSectionRow>
            <AToggle
              label={"MangoHud від MAKO" + R}
              description="Видимий оверлей MangoHud через MAKO (AutoFPS і так вантажить невидимий для замірів). Вимикає шейдери vkBasalt"
              checked={layer === "mangohud"}
              onChange={(v: boolean) => set({ external_vulkan_layer: v ? "mangohud" : "" })}
            />
          </PanelSectionRow>
          {layer === "mangohud" && T("mangohud_count_real_frames", "MangoHud: лише справжні кадри" + R)}
          {T("disable_mako", "Не завантажувати MAKO" + R, "Діагностика: наступний запуск гри без MAKO")}
          <Label>Ручні перевизначення</Label>
          {TX("gpu", "GPU" + R, "Назва, vendor:device або PCI — порожньо: авто")}
          {TX("dll", "Lossless.dll" + R, "Шлях до Lossless.dll — порожньо: автопошук")}
          {TX("active_in", "Процеси гри", "Імена процесів через кому (MAKO заповнює сам)")}
        </>
      )}
      <Note>
        {R.trim()} — діє після перезапуску гри.{resp.separate_power_modes ? ` Зараз редагуєш: ${mode === "docked" ? "док (від зарядки)" : mode === "handheld" ? "консоль (від батареї)" : "спільні"}.` : ""}
      </Note>
    </PanelSection>
  );
}

function MakoTab() {
  const appid = useSelected();
  const [info, setInfo] = useState<MakoInfo | null>(null);
  const [inst, setInst] = useState<MakoInstall | null>(null);
  const [profile, setProfile] = useState("mako");
  const [profLabel, setProfLabel] = useState("Default");
  const [resp, setResp] = useState<MakoProfileResp | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const [opts, reloadOpts] = useLaunchOptions(appid);
  const [editMode, setEditMode] = useState("");          // "" — поточне живлення; shared / handheld / docked

  const cfgSeq = useRef(0);
  const loadCfg = async () => {
    const n = ++cfgSeq.current;
    try {
      const pr = await makoCall<{ current_profile: string; profile_details: { profile_name: string; display_name: string; steam_app_id: string | number | null }[] }>("get_profiles");
      const own = pr.profile_details?.find((p) => appid !== null && String(p.steam_app_id) === String(appid));
      const name = own?.profile_name ?? pr.profile_details?.find((p) => p.profile_name === "mako")?.profile_name ?? pr.current_profile;
      const cfgResp = await makoCall<MakoProfileResp>("get_profile_config", name, editMode);
      const inst = await makoCall<MakoInstall>("check_mako_installed");
      if (n !== cfgSeq.current) return;          // уже вибрано іншу гру
      setProfile(name);
      setProfLabel(own ? `${own.display_name} (профіль гри)` : "Default");
      setResp(cfgResp);
      setInst(inst);
      setErr("");
    } catch (e) {
      if (n !== cfgSeq.current) return;
      setErr("MAKO не відповідає — плагін вимкнено або не встановлено");
      setResp(null);
    }
  };
  useEffect(() => {
    makoStatus(false).then(setInfo).catch(() => setInfo(null));
  }, []);
  useEffect(() => {
    loadCfg();
  }, [appid, editMode]);

  const cfg = resp?.config;
  const slideTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reloadTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => {
    if (slideTimer.current) clearTimeout(slideTimer.current);
    if (reloadTimer.current) clearTimeout(reloadTimer.current);
  }, []);
  const pendingSlide = useRef<MakoCfg>({});
  const slide = (changes: MakoCfg) => {
    if (resp) setResp({ ...resp, config: { ...resp.config, ...changes } });
    pendingSlide.current = { ...pendingSlide.current, ...changes };   // два повзунки поспіль — обидва
    if (slideTimer.current) clearTimeout(slideTimer.current);
    slideTimer.current = setTimeout(() => {
      const all = pendingSlide.current;
      pendingSlide.current = {};
      set(all);
    }, 500);
  };
  const set = async (changes: MakoCfg) => {
    if (!resp) return;
    setResp({ ...resp, config: { ...resp.config, ...changes } });
    try {
      // режим живлення — завжди явно: інакше MAKO пише у варіант поточного живлення
      const mode = resp.separate_power_modes ? resp.power_mode || "handheld" : "shared";
      const r = await makoCall<{ success: boolean; error?: string }>("update_profile_config_fields", profile, changes, mode);
      if (!r.success) throw new Error(r.error ?? "");
      if (reloadTimer.current) clearTimeout(reloadTimer.current);
      reloadTimer.current = setTimeout(loadCfg, 600);    // MAKO може сам виправити пов'язані поля
    } catch (e) {
      toaster.toast({ title: "MAKO", body: `Не збережено: ${e instanceof Error ? e.message : String(e)}` });
      loadCfg();
    }
  };

  const installPlugin = async (update: boolean) => {
    if (!info?.url || !info.sha256) return;
    setBusy("Decky завантажує MAKO…");
    try {
      // Decky сам покаже вікно підтвердження, завантажить (перевірить sha256) і встановить
      await deckyBackend().call("utilities/install_plugin", info.url, MAKO, info.latest, info.sha256 || "", update ? 2 : 0);
    } catch (e) {
      toaster.toast({ title: "MAKO", body: `Не вдалося: ${String(e)}` });
    }
    setBusy("");
  };

  const toggleGame = async (on: boolean) => {
    if (appid === null) return;
    let launcher = MAKO_RUN;
    try {
      const lo = await makoCall<{ launch_option?: string }>("get_launch_option");
      const m = (lo?.launch_option ?? "").match(/^(\S*mako-run)\b/);
      if (m) launcher = m[1];                    // той самий запис, що ставить сам MAKO
    } catch {
      /* MAKO не відповів — стандартний шлях */
    }
    const cur = await readLaunchOptions(appid);
    const ok = await writeOpts(appid, on ? addWrapper(cur, launcher) : removeFgLaunchers(cur));
    if (ok) {
      if (on) {
        await setGameEnabled(appid, true);
        await setSetting("fg_tool", "mako");
      }
      toaster.toast({ title: "AutoFPS", body: on ? "MAKO + AutoFPS — з наступного запуску гри" : "MAKO для цієї гри вимкнено" });
    }
    reloadOpts();
  };

  const notInstalled = info && !info.installed;
  const rendererOld = inst?.engine_update_required;
  return (
    <>
      <PanelSection>
        <div style={C.card}>
          <div style={{ fontSize: "13px", fontWeight: 600 }}>
            {notInstalled ? "MAKO не встановлено" : `MAKO ${info?.plugin ?? "…"}${info?.update ? ` · доступна ${info.latest}` : ""}`}
          </div>
          <div style={C.dim}>
            {notInstalled
              ? "Генерація кадрів MAKO FG для SteamOS"
              : rendererOld
                ? `Рендерер ${inst?.installed_engine_version ?? "?"} — потрібно ${inst?.expected_engine_version}`
                : info?.update ? "Налаштування й профілі збережуться" : `Рендерер ${inst?.installed_engine_version ?? info?.renderer ?? "?"} · актуальна версія`}
          </div>
        </div>
        {(notInstalled || info?.update) && info?.url && !info.sha256 && (
          <Note>GitHub не дав контрольну суму релізу — оновлення з AutoFPS вимкнено, онови через Decky</Note>
        )}
        {(notInstalled || info?.update) && info?.url && !!info.sha256 && (
          <PanelSectionRow>
            <ActionButton disabled={!!busy} onClick={() => installPlugin(!notInstalled)}>
              {busy || (notInstalled ? `Встановити MAKO ${info.latest}` : `Оновити MAKO до ${info.latest}`)}
            </ActionButton>
          </PanelSectionRow>
        )}
        {rendererOld && (
          <PanelSectionRow>
            <ActionButton
              disabled={!!busy}
              onClick={async () => {
                setBusy("Встановлюю рендерер MAKO…");
                try {
                  const r = await makoCall<{ success: boolean; message?: string; error?: string }>("install_mako");
                  toaster.toast({ title: "MAKO", body: r.success ? r.message ?? "Рендерер встановлено" : `Не вдалося: ${r.error}` });
                } catch (e) {
                  toaster.toast({ title: "MAKO", body: String(e) });
                }
                setBusy("");
                loadCfg();
              }}
            >
              {busy || "Встановити рендерер MAKO"}
            </ActionButton>
          </PanelSectionRow>
        )}
      </PanelSection>

      <PanelSection title="У грі">
        <GamePicker />
        {appid !== null && opts !== null && (
          <PanelSectionRow>
            <AToggle
              label="MAKO + AutoFPS"
              description={hasMako(opts) ? "Параметри: " + opts : "Додасть обидва лаунчери: mako-run → autofps-launch"}
              checked={hasMako(opts)}
              disabled={!!notInstalled}
              onChange={toggleGame}
            />
          </PanelSectionRow>
        )}
      </PanelSection>

      {cfg && <MakoSettings cfg={cfg} resp={resp!} profile={profile} profLabel={profLabel} editMode={editMode} setEditMode={setEditMode} set={set} slide={slide} reload={loadCfg} />}
      {err && !notInstalled && <Note>{err}</Note>}
    </>
  );
}

// ------------------------------------------------------------------ вкладка «Ще»

const RES_16_10 = [
  { w: 1920, h: 1200, label: "1920×1200 (рідна)" },
  { w: 1440, h: 900, label: "1440×900" },
  { w: 1280, h: 800, label: "1280×800" },
];

function GameResolution({ nativeH }: { nativeH: number }) {
  const appid = useSelected();
  const [res, setRes] = useState<string | null>(null);
  useEffect(() => {
    setRes(null);
    if (appid === null) return;
    try {
      Promise.resolve(SteamClient.Apps.GetResolutionOverrideForApp(appid)).then((r: string) => setRes(r || "Default")).catch(() => setRes("Default"));
    } catch {
      setRes("Default");
    }
  }, [appid]);
  if (appid === null || res === null || nativeH < 1080) return null;
  const idOf = (r: { w: number; h: number }) => (r.h >= nativeH ? "Default" : `${r.w}x${r.h}`);
  const sel = RES_16_10.some((r) => `${r.w}x${r.h}` === res && r.h < nativeH) ? res : "Default";
  return (
    <>
      <Label>Роздільність вибраної гри</Label>
      <Pills
        options={RES_16_10.map((r) => ({ id: idOf(r), label: `${r.h}p` }))}
        value={sel}
        onPick={async (v) => {
          try {
            SteamClient.Apps.SetAppResolutionOverride(appid, v);
            await setGameResolution(appid, v);
            setRes(v);
          } catch (e) {
            toaster.toast({ title: "AutoFPS", body: `Steam не змінив роздільність: ${String(e)}` });
          }
        }}
      />
      <Note>{RES_16_10.find((r) => idOf(r) === sel)?.label}</Note>
    </>
  );
}

function HealthPanel({ appid }: { appid: string | null }) {
  const [items, setItems] = useState<HealthItem[] | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    try {
      setItems(await health(appid));
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    run();
  }, [appid]);
  const bad = (items ?? []).filter((i) => i.level !== "ok");
  return (
    <PanelSection title="Самоперевірка">
      {items && bad.length === 0 && <Note>✓ Усе гаразд ({items.length} перевірок)</Note>}
      {bad.map((it) => (
        <div key={it.id} style={{ ...C.card, marginBottom: "6px" }}>
          <div style={{ fontSize: "13px", color: it.level === "error" ? "#ff6b6b" : C.warn }}>{it.title}</div>
          <div style={C.dim}>{it.detail}</div>
          {it.fix && !it.fix.startsWith("wrapper:") && (
            <ActionButton
              disabled={busy}
              onClick={async () => {
                const r = await healthFix(it.fix!);
                toaster.toast({ title: "AutoFPS", body: r.message });
                run();
              }}
            >
              Виправити
            </ActionButton>
          )}
        </div>
      ))}
      <PanelSectionRow>
        <ActionButton disabled={busy} onClick={run}>{busy ? "Перевіряю…" : "Перевірити ще раз"}</ActionButton>
      </PanelSectionRow>
    </PanelSection>
  );
}

function SoundSection() {
  const [awake, setAwake] = useState<boolean | null>(null);
  const [boost, setBoost] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    audioState(null)
      .then((r) => {
        setAwake(r.speakers_awake);
        setBoost(r.boost ?? 0);
      })
      .catch(() => setAwake(null));
  }, []);
  return (
    <PanelSection title="Звук">
      {boost !== null && (
        <>
          <Label>Гучніші динаміки</Label>
          <Pills
            options={[0, 6, 9, 12].map((d) => ({ id: String(d), label: d ? `+${d} дБ` : "Вимк." }))}
            value={String(boost)}
            onPick={async (id) => {
              if (busy) return;
              setBusy(true);
              try {
                const r = await setSpeakerBoost(Number(id));
                setBoost(r.boost);
                toaster.toast({ title: "AutoFPS", body: r.ok ? (r.boost ? `Динаміки +${r.boost} дБ` : "Підсилення вимкнено") : `Не вдалося: ${r.error}` });
              } catch (e) {
                toaster.toast({ title: "AutoFPS", body: `Не вдалося: ${String(e)}` });
              } finally {
                setBusy(false);
              }
            }}
          />
          <Note>
            Лише вбудовані динаміки: підсилення з м'яким обмежувачем (без хрипу на вибухах) і зрізом басу, якого динаміки не відтворюють.
            Звук чутно й на низьких кроках повзунка. Навушники, HDMI, Bluetooth — без змін. Почни з +6; +12 — найгучніше, але
            динаміки працюють на межі (можливе спотворення й нагрів на повній гучності)
          </Note>
        </>
      )}
      {awake !== null && (
        <PanelSectionRow>
          <AToggle
            label="Динаміки без клацань"
            description="Лише динаміки/навушники консолі: не «засинають» у тиші — без клацання на початку звуку. Трохи більше споживання"
            checked={awake}
            disabled={busy}
            onChange={async (v: boolean) => {
              setBusy(true);
              const r = await setSpeakersAwake(v);
              if (r.ok) setAwake(!!r.on);
              else toaster.toast({ title: "AutoFPS", body: `Не вдалося: ${r.error}` });
              setBusy(false);
            }}
          />
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <ActionButton
          disabled={busy}
          description="Якщо звук хрипить чи зник (напр. після сну). У запущеній грі звук може зникнути до її перезапуску"
          onClick={async () => {
            setBusy(true);
            const r = await restartAudio();
            toaster.toast({ title: "AutoFPS", body: r.ok ? "Звук перезапущено" : `Не вдалося: ${r.error}` });
            setBusy(false);
          }}
        >
          Перезапустити звук
        </ActionButton>
      </PanelSectionRow>
    </PanelSection>
  );
}

const withBuild = (v: string | null | undefined, b?: number | null) => (v && b ? `${v} (збірка ${b})` : v);

/** UE5 твік вимкнено для гри, що з ним падала: пояснення й кнопка «увімкнути лише для неї». */
function Ue5CrashNote({ st }: { st: Status }) {
  const [busy, setBusy] = useState(false);
  const a = st.ue5_crashed_appid;
  if (!st.ue5_crashed || !a || st.settings.ue5_tweak === false) return null;
  return (
    <>
      <Note>
        <span style={{ color: C.warn }}>⚠</span> Для {gameTitle(Number(a))} вимкнено після падіння
      </Note>
      <PanelSectionRow>
        <ActionButton
          disabled={busy}
          description="Твік знову додасться з наступного запуску цієї гри. Якщо впаде знову — AutoFPS знову вимкне"
          onClick={async () => {
            setBusy(true);
            const r = await ue5EnableGame(a).catch((e) => ({ ok: false, error: String(e) }));
            toaster.toast({ title: "AutoFPS", body: r.ok ? "UE5 твік для цієї гри — з наступного запуску" : `Не вдалося: ${r.error}` });
            setBusy(false);
          }}
        >
          Увімкнути для цієї гри
        </ActionButton>
      </PanelSectionRow>
    </>
  );
}

/** «Повернути всі ігри як було» — перед видаленням AutoFPS (два натискання). */
function RevertAllButton() {
  const [armed, setArmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const t = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(t.current), []);
  return (
    <PanelSectionRow>
      <ActionButton
        danger
        disabled={busy}
        description="Прибирає з усіх ігор FSR 4 Lite, твіки Engine.ini / boot.config, пропуск заставок і «лише читання»; графіка ігор повернеться до оригіналу при наступному запуску кожної гри. Налаштування AutoFPS лишаються"
        onClick={async () => {
          if (!armed) {
            setArmed(true);
            window.clearTimeout(t.current);
            t.current = window.setTimeout(() => setArmed(false), 8000);
            return;
          }
          setArmed(false);
          setBusy(true);
          try {
            const r = await revertAll();
            toaster.toast({
              title: "AutoFPS: ігри повернуто",
              body: `Змін прибрано: ${r.done}.` + (r.skipped.length ? ` Пропущено: ${r.skipped.join(", ")}.` : "") +
                (r.errors.length ? ` Помилки: ${r.errors.join("; ")}` : " Графіка — з наступного запуску кожної гри"),
            });
          } catch (e) {
            toaster.toast({ title: "AutoFPS", body: `Не вдалося: ${String(e)}` });
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? "Повертаю…" : armed ? "⚠ Точно? Натисни ще раз" : "Повернути всі ігри як було (перед видаленням)"}
      </ActionButton>
    </PanelSectionRow>
  );
}

function UpdatesSection() {
  const [info, setInfo] = useState<UpdInfo | null>(null);
  const [busy, setBusy] = useState("");
  const check = async () => {
    setBusy("Перевіряю…");
    try {
      setInfo(await checkUpdates());
    } catch (e) {
      toaster.toast({ title: "AutoFPS", body: `Не вдалося перевірити: ${String(e)}` });
    }
    setBusy("");
  };
  const deckyInstall = async (url: string, name: string, ver: string, sha: string) => {
    // Decky сам покаже вікно підтвердження, завантажить (перевірить sha256) і встановить
    await deckyBackend().call("utilities/install_plugin", url, name, ver, sha, 2);
  };
  const a = info?.autofps;
  const m = info?.mako;
  const h = info?.hlx;
  const row = (title: string, cur: string | null | undefined, latest: string | null | undefined, upd: boolean, err: string | undefined) => (
    <div style={{ display: "flex", justifyContent: "space-between", padding: "3px 0" }}>
      <span style={{ fontSize: "13px" }}>{title}</span>
      <span style={{ ...C.dim, color: upd ? C.warn : err ? "#ff6b6b" : C.ok }}>
        {err ? "помилка перевірки" : upd ? `${cur ?? "—"} → ${latest}` : `${cur ?? "—"} · актуальна`}
      </span>
    </div>
  );
  return (
    <PanelSection title="Оновлення">
      <PanelSectionRow>
        <ActionButton disabled={!!busy} onClick={check}>
          {busy || "Перевірити оновлення"}
        </ActionButton>
      </PanelSectionRow>
      {info && (
        <div style={C.card}>
          {info.error && <Note>Не вдалося: {info.error}</Note>}
          {a && row("AutoFPS", withBuild(a.current, a.current_build), withBuild(a.latest, a.latest_build), a.update, a.error)}
          {m && row("MAKO", m.plugin, m.latest, !!m.update, m.check_error)}
          {h && row("FSR 4 Lite + OptiScaler", h.installed ?? "не завантажено", h.latest, !!h.update, h.check_error)}
        </div>
      )}
      {a?.update && a.url && (
        <PanelSectionRow>
          <ActionButton disabled={!!busy || !a.sha256} onClick={() => deckyInstall(a.url, "AutoFPS", a.latest!, a.sha256)}>
            Оновити AutoFPS до {a.latest}
          </ActionButton>
        </PanelSectionRow>
      )}
      {m?.update && m.url && (
        <PanelSectionRow>
          <ActionButton disabled={!!busy || !m.sha256} onClick={() => deckyInstall(m.url, MAKO, m.latest!, m.sha256)}>
            Оновити MAKO до {m.latest}
          </ActionButton>
        </PanelSectionRow>
      )}
      {h?.update && (
        <PanelSectionRow>
          <ActionButton
            disabled={!!busy}
            onClick={async () => {
              setBusy("Завантажую FSR 4 Lite (~300 МБ)…");
              const r = await hlxUpdate();
              toaster.toast({ title: "AutoFPS", body: r.ok ? `FSR 4 Lite ${r.version}: ігри оновляться при наступному запуску` : `Не вдалося: ${r.error}` });
              setBusy("");
              check();
            }}
          >
            Оновити FSR 4 Lite до {h.latest}
            {h.verified === false ? " (ще не перевірена AutoFPS)" : ""}
          </ActionButton>
        </PanelSectionRow>
      )}
      {info && !a?.update && !m?.update && !h?.update && !info.error && <Note>✓ Усе актуальне</Note>}
    </PanelSection>
  );
}

function MoreTab({ st, update }: { st: Status; update: (k: keyof Settings, v: unknown) => Promise<void> }) {
  const s = st.settings;
  const ac = !!st.power?.ac;
  const other: keyof Settings = ac ? "bat_mode" : "ac_mode";
  const cur = !s[other] || s[other] === "same" ? s.mode : (s[other] as string);
  const stable = !!s.stable_mode;
  const power = stable ? "stable" : (s.auto_tdp ?? "off") !== "off" ? "battery" : "full";
  return (
    <>
      <PanelSection title="Головне">
        <Label>Керування</Label>
        <AToggle
          label="AutoFPS керує FPS"
          description="Ліміт FPS і живлення для ігор з AutoFPS. Вимкнено — лише підбір графіки й заміри"
          checked={s.enabled}
          onChange={(v) => update("enabled", v)}
        />
        <AToggle
          label="Підбір графіки"
          description="Знижує налаштування гри, лише якщо FPS не дотягує до цілі (вище твоїх — ніколи). Для всіх ігор"
          checked={s.autotune}
          onChange={(v) => update("autotune", v)}
        />
        <Label>Живлення</Label>
        <Pills
          small
          options={[
            { id: "full", label: "Повна" },
            { id: "battery", label: "Економія від батареї" },
            { id: "stable", label: "Стабільно й економно" },
          ]}
          value={power}
          onPick={async (v) => {
            if (v === "stable") {
              await update("auto_tdp", "battery");
              await update("stable_mode", true);
            } else {
              await update("stable_mode", false);
              await update("auto_tdp", v === "full" ? "off" : "battery");
            }
          }}
        />
        <Note>
          {power === "stable"
            ? "Замість VRR без ліміту — рівний ліміт, який гра тримає, і найтихіший профіль живлення (з турбо чи без), на якому він тримається — від батареї й від зарядки. Менше Вт і нагріву, рівні кадри. З MAKO на екрані ×2"
            : power === "battery"
              ? "Від батареї — найтихіший профіль, на якому гра тримає ліміт FPS. На зарядці профіль не змінюю"
              : "Профіль живлення не змінюю — його вибираєш ти або Steam (захист від перегріву лишається)"}
          {!st.power?.tdp_available ? ". Керування живленням на цьому пристрої недоступне" : ""}
        </Note>
        <PanelSectionRow>
          <FpsSlider label={ac ? "Ліміт від батареї" : "Ліміт від зарядки"} value={cur} maxHz={st.device.max_hz} vrr={!!st.device.vrr} onCommit={(m) => update(other, m)} />
        </PanelSectionRow>
        <MoreBlock id="main">
          <AToggle
            label="Турбо CPU: авто (експеримент)"
            description="У іграх, що впираються у відеокарту, порівнює сесії з турбо й без і лишає краще: без турбо відеокарті дістається більше з 23 Вт — холодніше, частота GPU рівніша"
            checked={!!s.boost_ab}
            disabled={stable}
            why={stable ? "Не діє в режимі «Стабільно й економно»: турбо там вибирає підбір живлення" : undefined}
            onChange={(v) => update("boost_ab", v)}
          />
          <AToggle
            label="Економія від батареї у VRR"
            description="Від батареї з лімітом «VRR»: тихіший профіль, поки гра має запас FPS (у 1,3 раза вище цілі). Без цього у VRR живлення не знижується"
            checked={!!s.vrr_eco}
            disabled={stable}
            why={stable ? "Не діє в режимі «Стабільно й економно»: там замість VRR рівний ліміт" : undefined}
            onChange={(v) => update("vrr_eco", v)}
          />
          <AToggle
            label="Вимикати режим Steam Deck в іграх"
            description="Ігри бачать звичайний ПК: усі налаштування графіки, кнопки Xbox, без урізаних пресетів для Deck. Діє з наступного запуску гри"
            checked={s.no_deck_mode ?? true}
            onChange={(v) => update("no_deck_mode", v)}
          />
          <AToggle
            label="30 FPS, коли не граєш"
            description="Пауза, меню Steam, ролик чи відійшов — 10 с без геймпада: 30 FPS (менше Вт і тепла). Перший рух — ліміт одразу назад. В іграх з MAKO не діє: ліміт MAKO посеред гри не чіпаємо"
            checked={s.idle_fps ?? true}
            onChange={(v) => update("idle_fps", v)}
          />
        </MoreBlock>
      </PanelSection>
      <PanelSection title="Графіка ігор">
        <AToggle
          label="Чиста картинка"
          description="Ігри на Unreal: без розмиття руху, зерна, хроматичної аберації й віньєтки — чіткіше на маленькому екрані й трохи легше. Ігри з античитом не чіпаються. З наступного запуску гри"
          checked={!!s.clean_picture}
          onChange={(v) => update("clean_picture", v)}
        />
        <AToggle
          label="UE5 твік"
          description="Ігри на Unreal Engine 5: кеш шейдерів, рівніший кадр, дешевші важкі ефекти (Engine.ini). Якщо гра впаде з ним, AutoFPS сам вимкне твік для неї. З наступного запуску гри"
          checked={s.ue5_tweak !== false}
          onChange={(v) => update("ue5_tweak", v)}
        />
        <Ue5CrashNote st={st} />
        <AToggle
          label="Пропуск заставок"
          description="Без логотипів видавця й рушія на старті. Відомі ігри (Lies of P, Jedi: Survivor, Ghost of Tsushima, God of War, Days Gone, Silent Hill 2, Starfield, Fallout 4, Skyrim…) — перевірений спосіб, інші на Unreal — загальний. Ігри з античитом не чіпаються. Вимкнути — повертає як було"
          checked={!!s.skip_intros}
          onChange={(v) => update("skip_intros", v)}
        />
      </PanelSection>
      <PanelSection title="Телевізор">
        <AToggle
          label="Авто для телевізора"
          description="При підключенні: картинка 16:9 без смуг і звук на телевізор; при відключенні — назад"
          checked={(s.dock_auto ?? true) && (s.dock_audio ?? true)}
          onChange={async (v) => {
            await update("dock_auto", v);
            await update("dock_audio", v);
          }}
        />
        <Label>Роздільність гри на ТВ</Label>
        <Pills
          options={[1080, 1440, 2160].map((h) => ({ id: String(h), label: h === 2160 ? "4K" : `${h}p` }))}
          value={String(s.tv_max_height ?? 1080)}
          onPick={(v) => update("tv_max_height", Number(v))}
        />
      </PanelSection>
      <PanelSection title="Вибрана гра">
        <GamePicker />
        <GameResolution nativeH={st.device.res?.[1] ?? 0} />
        <PanelSectionRow>
          <ActionButton
            onClick={async () => {
              const ok = await restoreOriginal();
              toaster.toast({ title: "AutoFPS", body: ok ? "Оригінальні налаштування гри повернуться при наступному запуску" : "Цю гру ще не запускали з AutoFPS" });
            }}
          >
            Повернути оригінальну графіку гри
          </ActionButton>
        </PanelSectionRow>
        {st.tune?.appid && (
          <PanelSectionRow>
            <ActionButton
              onClick={async () => {
                const r = await retune(st.tune!.appid);
                toaster.toast({ title: "AutoFPS", body: r.message });
              }}
            >
              Підібрати графіку заново
            </ActionButton>
          </PanelSectionRow>
        )}
      </PanelSection>
      <HealthPanel appid={st.appid ?? st.tune?.appid ?? null} />
      <PanelSection>
        <PanelSectionRow>
          <ActionButton
            onClick={async () => {
              const r = await collectDiagnostics();
              toaster.toast({ title: "AutoFPS", body: r.ok ? `Збережено ${r.path}` : `Не вдалося: ${r.error}` });
            }}
          >
            Зібрати діагностику
          </ActionButton>
        </PanelSectionRow>
        <RevertAllButton />
      </PanelSection>
      <EnergySection st={st} />
      <NexusSection />
      <UpdatesSection />
      <SoundSection />
      {st.events.length > 0 && (
        <PanelSection title="Останні дії">
          {st.events.slice(0, 4).map((e, i) => (
            <div key={`${e.t}-${i}`} style={{ padding: "2px 0 6px" }}>
              <div style={{ fontSize: "12px" }}>
                {hhmm(e.t)} · {e.title.replace(/^AutoFPS:?\s*/, "")}
              </div>
              <div style={C.dim}>{e.body}</div>
            </div>
          ))}
        </PanelSection>
      )}
    </>
  );
}

// ------------------------------------------------------------------ прокрутка геймпадом

/** Steam прокручує QAM лише до самого елемента у фокусі: опис / примітки під ним і низ вкладки
 *  лишаються за краєм (Steam додає лише 48 px scroll-padding), а оновлення даних змінює висоту.
 *  Тут — дотягування: при переході фокусу геймпадом показуємо елемент разом з текстом під ним,
 *  на останньому — до самого низу, на першому — до верху; при зміні висоти — тримаємо фокус у кадрі. */
const FOCUSABLE = "button, [tabindex]";

function scrollParent(n: HTMLElement | null): HTMLElement | null {
  for (let p = n?.parentElement; p; p = p.parentElement) {
    const oy = getComputedStyle(p).overflowY;
    if ((oy === "auto" || oy === "scroll") && p.scrollHeight > p.clientHeight + 2) return p;
  }
  return null;
}

/** Низ елемента разом із текстом (без кнопок), що йде одразу за ним. */
function blockBottom(target: HTMLElement, root: HTMLElement): number {
  let node: HTMLElement = (target.closest("[data-afps-block]") as HTMLElement) || target;
  let bottom = node.getBoundingClientRect().bottom;
  for (let up = 0; up < 4 && node !== root; up++) {
    let sib = node.nextElementSibling as HTMLElement | null;
    let n = 0;
    while (sib && n < 3 && !sib.matches(FOCUSABLE) && !sib.querySelector(FOCUSABLE)) {
      bottom = Math.max(bottom, sib.getBoundingClientRect().bottom);
      sib = sib.nextElementSibling as HTMLElement | null;
      n++;
    }
    if (n || sib) break;                      // за елементом є сусіди — далі не піднімаємось
    node = node.parentElement as HTMLElement;
    if (!node) break;
  }
  return bottom;
}

function useGamepadScroll(root: { current: HTMLDivElement | null }, ready: boolean) {
  useEffect(() => {
    const el = root.current;
    if (!el) return;
    let raf = 0;
    let touch = false;                                      // дотик — не геймпад: прокрутку не чіпаємо
    const lastFocusable = () => {
      const all = Array.from(el.querySelectorAll<HTMLElement>(FOCUSABLE)).filter((x) => x.offsetParent !== null);
      return { first: all[0], last: all[all.length - 1] };
    };
    const rel = (x: HTMLElement | undefined, t: HTMLElement) => !!x && (x === t || x.contains(t) || t.contains(x));
    const adjust = (t: HTMLElement, smooth: boolean) => {
      if (!t.isConnected || t.ownerDocument.activeElement !== t || !el.contains(t)) return;
      const sc = scrollParent(t);
      if (!sc) return;
      const behavior: ScrollBehavior = smooth ? "smooth" : "auto";
      const { first, last } = lastFocusable();
      if (rel(last, t)) return sc.scrollTo({ top: sc.scrollHeight, behavior });
      if (rel(first, t)) return sc.scrollTo({ top: 0, behavior });
      const c = sc.getBoundingClientRect();
      const r = t.getBoundingClientRect();
      if (!r.height) return;
      const pad = 14;
      const bottom = Math.min(blockBottom(t, el), r.top + c.height - 2 * pad);   // сам елемент — завжди видно
      let delta = 0;
      if (bottom > c.bottom - pad) delta = bottom - c.bottom + pad;
      else if (r.top < c.top + pad) delta = r.top - c.top - pad;
      if (Math.abs(delta) > 1) sc.scrollTo({ top: sc.scrollTop + delta, behavior });
    };
    const onFocus = (e: FocusEvent) => {
      if (touch) return;
      const t = e.target as HTMLElement;
      cancelAnimationFrame(raf);
      // одразу після власного scrollIntoView Steam — однією плавною анімацією до потрібної межі
      raf = requestAnimationFrame(() => adjust(t, true));
    };
    const onPointer = () => {
      touch = true;
      window.setTimeout(() => (touch = false), 400);
    };
    // вміст змінив висоту (оновлення статусу) — тримаємо в кадрі те, що у фокусі
    const ro = typeof ResizeObserver !== "undefined"
      ? new ResizeObserver(() => {
          const a = el.ownerDocument.activeElement as HTMLElement | null;
          if (a && el.contains(a) && !touch) adjust(a, false);
        })
      : null;
    ro?.observe(el);
    el.addEventListener("focusin", onFocus);
    el.addEventListener("pointerdown", onPointer, true);
    return () => {
      el.removeEventListener("focusin", onFocus);
      el.removeEventListener("pointerdown", onPointer, true);
      ro?.disconnect();
      cancelAnimationFrame(raf);
    };
  }, [ready]);
}

// ------------------------------------------------------------------ панель

function Content() {
  const [st, setSt] = useState<Status | null>(null);
  const [tab, setTabState] = useState(lastTab);
  const visible = useQuickAccessVisible();
  const rootRef = useRef<HTMLDivElement>(null);
  const lastJson = useRef("");
  const setTab = (t: string) => {
    lastTab = t;
    setTabState(t);
  };
  useEffect(() => {
    tabListeners.add(setTabState);
    return () => {
      tabListeners.delete(setTabState);
    };
  }, []);

  useEffect(() => {
    if (!visible) return; // меню закрите — нічого не опитуємо
    let alive = true;
    const poll = async () => {
      try {
        const s = await getStatus(runningAppId() ?? lastSelected);
        const j = JSON.stringify(s);
        if (alive && j !== lastJson.current) {
          lastJson.current = j;
          setSt(s);
        }
      } catch {
        /* бекенд ще стартує */
      }
    };
    poll();
    const id = setInterval(poll, 1500);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [visible]);

  useGamepadScroll(rootRef, !!st);
  if (!st) {
    return (
      <PanelSection>
        <PanelSectionRow>
          <Field label="Завантаження…" />
        </PanelSectionRow>
      </PanelSection>
    );
  }
  const update = async (key: keyof Settings, value: unknown) => {
    await setSetting(key, value);
    setSt((cur) => (cur ? { ...cur, settings: { ...cur.settings, [key]: value } as Settings } : cur));
  };
  return (
    <div ref={rootRef} style={{ paddingBottom: "28px" }}>
      <PanelSection>
        <TabBar tab={tab} setTab={setTab} />
      </PanelSection>
      {tab === "game" && <GameTab st={st} update={update} />}
      {tab === "fsr" && <FsrTab />}
      {tab === "mako" && <MakoTab />}
      {tab === "more" && <MoreTab st={st} update={update} />}
    </div>
  );
}

export default definePlugin(() => {
  // Сповіщення від бекенда показуємо навіть коли меню плагіна закрите
  const onToast = (title: string, body: string) => toaster.toast({ title, body });
  addEventListener<[string, string]>("autofps_toast", onToast);

  // Ліміт справжніх кадрів через обмежувач MAKO (base_fps_cap) — діє посеред гри, без MangoHud.
  // Запис і повернення виконуються по черзі (повернення не обжене запис).
  type CapRec = { profile: string; mode: string; orig: number; ours: number };
  let capChain: Promise<unknown> = Promise.resolve();
  const serial = (fn: () => Promise<unknown>) => {
    capChain = capChain.then(fn, fn);
  };
  const capFields = async (appid: string, ac: boolean) => {
    let profile = "";
    try {
      // профіль, який рендерер MAKO справді застосував до гри (може відрізнятися від прив'язки за appid)
      const rt = await makoCall<{ contexts?: { requested?: { name?: string } }[] }>("get_runtime_status", "", appid);
      profile = rt?.contexts?.[0]?.requested?.name ?? "";
    } catch {
      /* старіший MAKO — запасний спосіб нижче */
    }
    if (!profile) {
      const pr = await makoCall<{ current_profile?: string; profile_details?: { profile_name: string; steam_app_id: string | number | null }[] }>("get_profiles");
      profile = pr?.profile_details?.find((d) => String(d.steam_app_id) === appid)?.profile_name ?? pr?.current_profile ?? "mako";
    }
    const probe = await makoCall<{ separate_power_modes?: boolean }>("get_profile_config", profile, "shared");
    const mode = probe?.separate_power_modes ? (ac ? "docked" : "handheld") : "shared";
    const cfg = await makoCall<{ config?: Record<string, unknown> }>("get_profile_config", profile, mode);
    return { profile, mode, cfg: cfg?.config ?? {} };
  };
  const onMakoCap = (ev: { appid: string; cap: number; ac: boolean }) =>
    serial(async () => {
      try {
        const { profile, mode, cfg } = await capFields(ev.appid, ev.ac);
        if (cfg.adaptive || cfg.dynamic_cadence_recovery) {
          await makoCapResult(false, "adaptive");
          return;
        }
        await makoCapSaved({ profile, mode, orig: Number(cfg.base_fps_cap ?? 0), ours: ev.cap });
        const u = await makoCall<{ success?: boolean; error?: string; config?: Record<string, unknown> }>(
          "update_profile_config_fields", profile, { base_fps_cap: ev.cap }, mode);
        const okVal = u?.config ? Number(u.config.base_fps_cap ?? -1) === ev.cap : true;   // MAKO може мовчки обнулити
        await makoCapResult(u?.success !== false && okVal, u?.error ?? (okVal ? "" : "MAKO обнулив ліміт"));
      } catch (e) {
        await makoCapResult(false, String(e)).catch(() => false);
      }
    });
  const onMakoCapRestore = (data: { recs?: Record<string, CapRec> } | null) =>
    serial(async () => {
      const recs = Object.values(data?.recs ?? {});
      if (!recs.length) return;
      let ok = true;
      for (const rec of recs) {
        try {
          const cfg = await makoCall<{ config?: Record<string, unknown> }>("get_profile_config", rec.profile, rec.mode);
          // гравець сам змінив ліміт у MAKO — не чіпаємо
          if (Number(cfg?.config?.base_fps_cap ?? 0) === Number(rec.ours)) {
            await makoCall("update_profile_config_fields", rec.profile, { base_fps_cap: Number(rec.orig) || 0 }, rec.mode);
          }
        } catch {
          ok = false;                        // MAKO недоступний — спробуємо при наступному старті
        }
      }
      if (ok) await makoCapCleared();
    });
  addEventListener<[{ appid: string; cap: number; ac: boolean }]>("autofps_mako_cap", onMakoCap);
  addEventListener<[{ recs?: Record<string, CapRec> } | null]>("autofps_mako_cap_restore", onMakoCapRestore);
  makoCapPending().then((r) => r && onMakoCapRestore(r)).catch(() => undefined);
  makoCapResend().catch(() => undefined);

  // Кнопки Steam / «…» (меню Steam): наступна зміна ліміту FPS — вибір гравця, а не Steam
  let keyReg: any = null;
  let keyT = 0;
  try {
    keyReg = SteamClient.System.UI.RegisterForSystemKeyEvents?.((e: { eKey?: number }) => {
      if (Date.now() - keyT < 3000) return;
      keyT = Date.now();
      qamSeen(e?.eKey ?? -1).catch(() => false);   // перевірено на Legion Go S: «…» → eKey 1
    });
  } catch {
    /* старий Steam без цієї події */
  }

  // Гра запущена без AutoFPS — підказуємо один раз за запуск
  const warned = new Set<number>();
  const makoTried = new Set<number>();
  let seenSince: Record<number, number> = {};
  let lastRunning: number | null = null;
  const watch = window.setInterval(async () => {
    const running = runningAppId();
    if (running !== lastRunning) {
      lastRunning = running;
      applySystemRes(); // Steam міг скинути обмеження при запуску гри
    }
    if (running === null) {
      seenSince = {};
      warned.clear();
      makoTried.clear();                                     // наступний запуск — нова спроба (presets_done стереже повтор)
      return;
    }
    seenSince[running] ??= Date.now();
    if (!makoTried.has(running) && Date.now() - seenSince[running] >= 60000) {
      makoTried.add(running);
      applyMakoPreset(running).catch(() => undefined);
    }
    if (warned.has(running) || Date.now() - seenSince[running] < 20000) return;
    try {
      const status = await getStatus();
      warned.add(running);
      if (status.appid === null) {
        toaster.toast({ title: "AutoFPS не працює в цій грі", body: "Гру запущено без AutoFPS. Меню плагіна → Гра → Увімкнути, і перезапусти гру" });
      }
    } catch {
      /* бекенд недоступний */
    }
  }, 5000);

  // Телевізор: у момент підключення — роздільність ігор 16:9, при відключенні — назад 16:10
  let dockKey: string | null = null;
  let tvSize: [number, number] | null = null;
  const applySystemRes = () => {
    if (!tvSize) return;
    try {
      SteamClient.System.DisplayManager?.SetGamescopeInternalResolution(tvSize[0], tvSize[1]);
    } catch {
      /* старий Steam без цієї функції */
    }
  };
  const dockSync = async () => {
    let d: DisplayState;
    try {
      d = await displayState();
    } catch {
      return;
    }
    tvSize = d.enabled && d.external && d.render ? d.render : null;
    applySystemRes();
    const key = d.enabled && d.external ? `${d.external.connector}:${d.external.w}x${d.external.h}` : "";
    if (key === dockKey) return;
    const first = dockKey === null;
    dockKey = key;
    const target = key ? d.games : d.handheld;
    let n = 0;
    for (const [id, r] of Object.entries(target)) {
      try {
        SteamClient.Apps.SetAppResolutionOverride(Number(id), r);
        n++;
      } catch {
        /* гру видалено */
      }
    }
    if (!key) await displayRestored().catch(() => false);
    if (first && !key) return;
    const s0 = Object.values(d.games)[0]?.replace("x", "×") ?? "1080p";
    toaster.toast({
      title: key ? "AutoFPS: телевізор підключено" : "AutoFPS: екран консолі",
      body: key
        ? `${d.external!.w}×${d.external!.h} — ігри рендерять у 16:9 до ${s0}${n ? `, ${n} ігор` : ""}. Запущену гру перезапусти`
        : "Роздільність ігор повернуто до 16:10",
    });
  };
  dockSync();
  const onDisplay = () => {
    dockSync();
  };
  addEventListener("autofps_display", onDisplay);

  return {
    name: "AutoFPS",
    titleView: (
      <div className={staticClasses.Title} style={{ display: "flex", alignItems: "center", gap: "10px", flex: 1, minWidth: 0, paddingTop: 0 }}>
        <div
          style={{
            width: "30px",
            height: "30px",
            borderRadius: "9px",
            background: "linear-gradient(135deg,#5b6cff,#b24bff)",
            boxShadow: "0 0 12px rgba(150,90,255,0.55)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
          }}
        >
          <FaMagic size={15} color="#fff" />
        </div>
        <div style={{ flex: 1, fontWeight: 700 }}>AutoFPS</div>
        <FButton
          onClick={() => openTab("more")}
          style={{ width: "34px", minWidth: "34px", height: "30px", padding: 0, display: "flex", alignItems: "center", justifyContent: "center" }}
        >
          <FaCog size={16} />
        </FButton>
      </div>
    ),
    content: <Content />,
    icon: <FaMagic />,
    onDismount() {
      removeEventListener("autofps_toast", onToast);
      removeEventListener("autofps_mako_cap", onMakoCap);
      removeEventListener("autofps_mako_cap_restore", onMakoCapRestore);
      window.clearInterval(watch);
      removeEventListener("autofps_display", onDisplay);
      try {
        keyReg?.unregister?.();
      } catch {
        /* уже знято */
      }
    },
  };
});
