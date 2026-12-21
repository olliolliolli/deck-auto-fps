import {
  Focusable,
  Field,
  NavEntryPositionPreferences,
  PanelSection,
  PanelSectionRow,
  SliderField,
  staticClasses,
  TextField,
  findModuleExport,
  useQuickAccessVisible,
} from "@decky/ui";
import { addEventListener, callable, definePlugin, removeEventListener, toaster } from "@decky/api";
import { memo, useEffect, useMemo, useRef, useState } from "react";
import { FaCloud, FaCog, FaDesktop, FaGamepad, FaLayerGroup, FaLeaf, FaMagic, FaTachometerAlt } from "react-icons/fa";
import {
  addWrapper,
  hasWrapper,
  isOldWrapper,
  readLaunchOptions,
  removeMakoRun,
  removeWrapper,
  setMakoDisabled,
  writeLaunchOptions,
} from "./launchOptions";
import { fpsLabel, fpsSpan, fpsToMode, fpsToPos, gamePickerOptions, hasMako, hhmm, smoothText, withBuild } from "./format";
import { registerSleep } from "./sleep";
import { followRunning, nothingSelected, selectedGame, selectGame, selListeners, useSelected } from "./selection";
import { gameImage, gameNames, gameTitle, runningAppId } from "./steamApps";
import type { Energy, Game, Settings, Status } from "./types";
import { ProfileCard } from "./ui/ProfileCard";
import { LastGameCard } from "./ui/LastGameCard";
import { LowFloor } from "./ui/LowFloor";
import { C } from "./ui/theme";
import { Ue5CrashNote, Ue5Section } from "./ui/Ue5Section";
import { LessonsNote } from "./ui/LessonsNote";
import { CleanupSection } from "./ui/CleanupSection";
import { DOCK_PREV, UninstallSection } from "./ui/UninstallSection";
import { PreparedBanner } from "./ui/PreparedBanner";
import { ActionButton, AToggle, BigButton, Check, FButton, FooterNote, Label, MoreBlock, Note, Pills, Select } from "./ui/widgets";
import { appliedQuietRes, planQuietRes, QUIET_PREV, settleQuietRes, type QuietOp } from "./quietRes";
import { errText, must, safe, toastErr, useAct } from "./ui/act";
import { capRestored, life, mayWrite } from "./lifecycle";
import iconUrl from "../assets/icon.png";
import plateUrl from "../assets/plate.jpg";

/** Кнопка плагіна в списку Decky: плашка AutoFPS на всю кнопку, фіолетова рамка й фокус.
 *  Лише CSS, обмежений нашою кнопкою (:has(img.afps-logo)); назву Decky ховаємо (div без style),
 *  значок оновлення (div зі style) лишається. overflow кнопки не чіпаємо: значок виступає за край. */
const AFPS_BTN = `
button.DialogButton:has(> div > img.afps-logo){padding:3px!important;border-radius:6px!important;
  background:linear-gradient(180deg,#1d1840,#0f0c22)!important;
  box-shadow:inset 0 0 0 1px rgba(140,110,255,.35),0 0 6px rgba(110,80,255,.3)!important}
button.DialogButton.gpfocus:has(> div > img.afps-logo),
button.DialogButton:active:has(> div > img.afps-logo){
  background:linear-gradient(135deg,#4f6bff,#9a4dff)!important;
  box-shadow:0 0 0 2px #ffffff,0 0 14px 3px rgba(150,110,255,.75)!important}
button.DialogButton:has(> div > img.afps-logo)>div{justify-content:center!important}
button.DialogButton:has(> div > img.afps-logo)>div>div:not([style]){display:none!important}
img.afps-logo{display:block;width:100%;height:48px;object-fit:cover;border-radius:4px}`;

const AFPS_PANEL = `
.afps-panel [class*="PanelSectionTitle"] {
  color: ${C.label.color};
  font-size: 13px;
  line-height: 18px;
  font-weight: 700;
  letter-spacing: .035em;
  white-space: normal;
  overflow-wrap: anywhere;
}
.afps-panel :is(input,textarea,[role="slider"],[tabindex]):is(.gpfocus,:focus-visible):not(button) {
  outline: 2px solid white;
  outline-offset: -2px;
  box-shadow: ${C.focus};
}`;

const LogoButton = () => (
  <>
    <style>{AFPS_BTN}</style>
    <img className="afps-logo" src={plateUrl} alt="AutoFPS" draggable={false} />
  </>
);

declare const SteamClient: any;

// ------------------------------------------------------------------ типи й виклики бекенда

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

const gamePreset = callable<[appid: number], { name: string; mako: Record<string, Record<string, unknown>>; done: boolean } | null>("game_preset");
const gamePresetDone = callable<[appid: number, ok: boolean, note: string], boolean>("game_preset_done");

/** Перевірений набір MAKO для гри (Space Marine 2): MAKO створює профіль гри лише поки вона йде —
 *  тому під час гри (через хвилину) і лише якщо власного профілю гри в MAKO ще немає. */
async function applyMakoPreset(appid: number): Promise<void> {
  const p = await gamePreset(appid).catch(() => null);
  if (!p || p.done || !mayWrite()) return;
  const same = (cfg: Record<string, unknown> | undefined, want: Record<string, unknown>) =>
    !!cfg && Object.entries(want).every(([k, v]) => cfg[k] === v);
  let mine: string | null = null;                          // профіль, який створили саме ми
  for (let i = 0; i < 5; i++) {
    if (!mayWrite()) return;                               // плагін вивантажено — у MAKO більше не пишемо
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
        if (!mayWrite()) return;
        const r = await makoCall<{ success: boolean; profile_name?: string; message?: string; error?: string }>("capture_game_profile", String(appid), p.name, "mako");
        if (!r?.success || !r.profile_name) throw new Error(r?.error || "MAKO ще не бачить гру");
        if (!/created/i.test(r.message ?? "")) {
          await gamePresetDone(appid, false, `MAKO прив'язав наявний профіль «${r.profile_name}» — не чіпаю`);
          return;
        }
        mine = r.profile_name;
        await makoCapClone("mako", mine).catch(() => false);   // наш тимчасовий ліміт у копії — теж повернеться
      }
      const cfg = await makoCall<{ separate_power_modes?: boolean }>("get_profile_config", mine, "");
      const modes: [string, Record<string, unknown>][] = cfg?.separate_power_modes
        ? [["handheld", p.mako.handheld ?? {}], ["docked", p.mako.docked ?? p.mako.handheld ?? {}]]
        : [["", p.mako.handheld ?? {}]];
      for (const [mode, fields] of modes) {
        if (!mayWrite()) return;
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
    if (runningAppId() !== appid || !mayWrite()) return;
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
  const [busy, act] = useAct();
  // збій перевірки — лишаємо попередній стан (кнопки не зникають з-під фокуса)
  const load = (check = false) => nexusStatus(check).then(setNx).catch(() => undefined);
  useEffect(() => {
    load();
  }, []);
  const addToSteam = async (path?: string) => {
    const exe = path || nx?.path;
    if (!exe) return;
    const games = await listGames().catch(() => [] as Game[]);   // список не прочитано — додаємо (Steam сам не дублює назву)
    if (games.some((g) => g.shortcut && g.name === "Xbox (Nexus)")) {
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
    <PanelSection title={`Xbox / Game Pass · ${ALL}`}>
      <div style={C.card}>
        <div style={C.heading}>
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
            description="Завантажить Nexus з GitHub (~130 МБ) і перевірить контрольну суму. Неофіційний клієнт: акаунт Microsoft — на твій ризик"
            onClick={async () => {
              const r = await act("Завантажую Nexus (~130 МБ)…", async () => must(await nexusInstall()));
              await load();
              if (r) {
                toaster.toast({ title: "AutoFPS", body: `Nexus ${r.version ?? ""} встановлено` });
                await addToSteam(r.path);
              }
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
                  const r = await act("…", async () => must(await nexusSetRoot(id)));
                  if (r) toaster.toast({ title: "AutoFPS", body: `Нові ігри Nexus — у ${r.root}` });
                  load();
                }}
              />
              <Note>Nexus пропонуватиме це місце при встановленні («Install location»), для окремої гри його можна змінити. Уже встановлені ігри не переносяться</Note>
            </>
          )}
          <PanelSectionRow>
            <ActionButton onClick={() => addToSteam()} description="Ярлик «Xbox (Nexus)» у бібліотеці Steam: з нього входиш в акаунт і ставиш ігри">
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
              description={nx.ours ? "Прибирає лише програму: ігри, сейви й акаунт лишаються, але ярлики ігор не запускатимуться, доки не встановиш Nexus знову" : "Nexus ставив не AutoFPS: прибери його так само, як ставив"}
              onClick={async () => {
                const r = await act("Прибираю Nexus…", async () => must(await nexusRemove()));
                if (r) toaster.toast({ title: "AutoFPS", body: "Nexus прибрано" });
                load();
              }}
            >
              {busy === "Прибираю Nexus…" ? busy : "Прибрати Nexus"}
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
  ratio?: number;
  ratio_mode?: string;
  mode_eff?: string;
  verdict: { ok: boolean; detail: string } | null;
};
type HlxStatus = {
  installed: string | null;
  latest: string | null;
  update: boolean;
  /** остання версія на GitHub перевірена AutoFPS */
  verified?: boolean;
  /** встановлена (завантажена) версія перевірена AutoFPS */
  installed_verified?: boolean;
  /** остання версія, яку AutoFPS перевірив */
  verified_version?: string;
  check_error: string;
  game: HlxGame | null;
};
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
const setGameQuiet = callable<[appid: string, on: boolean], boolean>("set_game_quiet");
/** 0.99.5: ліміт FPS окремої гри; mode null — «як для всіх ігор» */
const setGameLimit = callable<[appid: string, ac: boolean, mode: string | null], boolean>("set_game_limit");
const makoCapClone = callable<[src: string, dst: string], boolean>("mako_cap_clone");
const quietResState = callable<[], { want: Record<string, string>; tv: boolean; res: string }>("quiet_res_state");
const quietResApplied = callable<[apps: string[]], boolean>("quiet_res_applied");
const restoreOriginal = callable<[appid?: string], boolean>("restore_original");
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
const hlxSetMode = callable<[appid: number, mode: string | null], { ok: boolean; error?: string; ratio_mode?: string; next_launch?: boolean }>("hlx_set_mode");
/** Режим апскейлера (як пресет DLSS / FSR у меню гри) — примусово через OptiScaler. */
const UPSCALE: { data: string; label: string }[] = [
  { data: "game", label: "Як вибрала гра" },
  { data: "quality", label: "Якість · рендер 67 %" },
  { data: "balanced", label: "Баланс · рендер 59 %" },
  { data: "performance", label: "Продуктивність · рендер 50 %" },
  { data: "ultra", label: "Ультра-продуктивність · рендер 33 %" },
];
const upLabel = (m: string) => UPSCALE.find((o) => o.data === m)?.label.split(" · ")[0] ?? m;
const makoStatus = callable<[force?: boolean], MakoInfo>("mako_status");
const audioState = callable<[appid?: number | null], { latency: number; known: boolean; speakers_awake: boolean; boost?: number; boost_choices?: number[] }>("audio_state");
const setSpeakerBoost = callable<[db: number], { ok: boolean; boost: number; error?: string }>("set_speaker_boost");
const setAudioLatency = callable<[appid: number, ms: number], { ok: boolean; error?: string }>("set_audio_latency");
const setSpeakersAwake = callable<[on: boolean], { ok: boolean; on?: boolean; error?: string }>("set_speakers_awake");
const restartAudio = callable<[], { ok: boolean; error?: string }>("restart_audio");
const qamSeen = callable<[key?: number], boolean>("qam_seen");
const onSuspendCall = callable<[], boolean>("on_suspend");
const onResumeCall = callable<[], boolean>("on_resume");
type RevertResp = { ok: boolean; done: number; skipped: string[]; errors: string[]; done_list?: string[] };
const revertAll = callable<[], RevertResp>("revert_all");
type UpdInfo = {
  autofps?: {
    current: string;
    current_build?: number | null;
    latest: string | null;
    latest_build?: number | null;
    url: string;
    sha256: string;
    update: boolean;
    error: string;
    channel?: "stable" | "test";
    prerelease?: boolean;
  };
  mako?: MakoInfo;
  hlx?: HlxStatus;
  error?: string;
};
const checkUpdates = callable<[], UpdInfo>("check_updates");
type PluginVer = { version: string; build: number | null; channel: "stable" | "test" };
const pluginVersion = callable<[], PluginVer>("plugin_version");

// MAKO має власний бекенд у Decky — його налаштування пишемо через його ж API (він сам перевіряє й
// зберігає conf.toml, тож нічого не перезатирається)
const MAKO = "MAKO - Frame Generation";
const deckyBackend = () => (window as any).DeckyBackend;
function makoCall<T>(method: string, ...args: unknown[]): Promise<T> {
  return deckyBackend().call("loader/call_plugin_method", MAKO, method, ...args);
}

// ------------------------------------------------------------------ вигляд

function GameCard({ appid, running, enabled }: { appid: number | null; running: boolean; enabled: boolean | null }) {
  if (appid === null) return <div style={{ ...C.card, ...C.dim }}>Вибери гру нижче</div>;
  const img = gameImage(appid);
  return (
    <div style={{ ...C.card, display: "flex", gap: "8px", alignItems: "center", marginTop: "8px", padding: "8px" }}>
      {img ? (
        <img
          src={img}
          onError={(e) => ((e.target as HTMLImageElement).style.visibility = "hidden")}
          style={{ width: "84px", height: "40px", flexShrink: 0, objectFit: "cover", borderRadius: "6px", background: "#1b1838" }}
        />
      ) : (
        <div style={{ width: "84px", height: "40px", flexShrink: 0, borderRadius: "6px", background: "linear-gradient(135deg,#3a2f7a,#1b1838)" }} />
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
    } catch (e) {
      toastErr(e);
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
        {/* 0.95.1: дві кнопки відмови без дії виглядали однаково — є дія: «Не треба»; лише порада: «Зрозуміло».
            Обидві ховають саме цю пораду, доки ситуація не зміниться (інша підкачка, інші вати) */}
        <FButton
          disabled={busy}
          style={{ flex: 1, minWidth: 0, padding: "6px 0", borderRadius: "10px", fontSize: "12px", background: C.pill }}
          onClick={() => act(() => adviceDismiss(appid, it.id, null))}
        >
          {it.action ? "Не треба" : "Зрозуміло"}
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
  // живі дані — лише коли вибрана гра і є запущена; інакше — остання гра вибраної
  const live = appid !== null && st.appid != null && String(st.appid) === String(appid) ? st.energy : null;
  const e: (Energy & { fps?: number }) | null | undefined = live?.soc != null ? live : adv?.last;
  if (!e || e.soc == null) {
    return (
      <PanelSection title="Енергія">
        <Note>Після гри від батареї (від 5 хв) тут з'явиться, на що йде енергія: графіка, процесор, екран, частка MAKO</Note>
      </PanelSection>
    );
  }
  const total = e.sys ?? null;
  const parts = [
    { k: "Графіка", v: e.gfx != null && e.cpu != null && e.misc != null ? Math.max(0, (e.soc ?? 0) - (e.cpu ?? 0) - (e.misc ?? 0)) : null, c: "#7c6bff" },
    { k: "Процесор", v: e.cpu, c: "#ffb547" },
    { k: "Решта APU", v: e.misc, c: "#b48cff" },
    { k: "Екран і решта", v: e.rest, c: "#4cd964" },
  ].filter((p) => p.v != null && (p.v as number) > 0.05) as { k: string; v: number; c: string }[];
  const sum = parts.reduce((a, p) => a + p.v, 0) || 1;
  return (
    <PanelSection title={live?.soc != null ? "Енергія · зараз" : "Енергія · остання гра"}>
      <div style={C.card}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", flexWrap: "wrap", gap: "2px 8px" }}>
          <span style={C.metric}>{total != null ? `Система ${total.toFixed(1)} Вт` : "Від зарядки — лише APU"}</span>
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
        {live?.throttle === "power" && <div style={{ ...C.dim, color: C.warn }}>APU упирається в стелю живлення</div>}
        {live?.throttle === "hot" && <div style={{ ...C.dim, color: "#ff6b6b" }}>APU обмежує частоти через температуру</div>}
      </div>
      {(adv?.items ?? []).slice(1).map((it) => (
        <div key={it.id} style={{ ...C.dim, padding: "6px 0 0" }}>
          • <b style={{ color: "#dfe6ef" }}>{it.title}</b> — {it.body}
        </div>
      ))}
      <Note>Порада, як заощадити, — у вкладці «Гра» після гри. Нижчий ліміт FPS сам мало економить: споживання здебільшого задає живлення</Note>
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
  const sharpT = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(sharpT.current), []);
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
            onChange={(v: number) => {
              // повзунок — одразу, у Steam — після зупинки (не запит на кожен крок)
              setSc({ ...sc, ...(sharp === "fsr" ? { fsr: v } : { nis: v }) });
              window.clearTimeout(sharpT.current);
              sharpT.current = window.setTimeout(() => upd((x) => (sharp === "fsr" ? x.set_fsr_sharpness(v) : x.set_nis_sharpness(v))), 350);
            }}
          />
        </PanelSectionRow>
      )}
      <Note>Чим розтягувати картинку, коли гра рендерить нижче за роздільність екрана. Те саме, що Steam → Продуктивність. З FSR 4 Lite не потрібно</Note>
    </>
  );
}


const TABS = [
  { id: "game", label: "Гра", Icon: FaGamepad },
  { id: "fsr", label: "FSR 4", Icon: FaMagic },
  { id: "mako", label: "MAKO", Icon: FaLayerGroup },
  { id: "mode", label: "Режим", Icon: FaTachometerAlt },
  { id: "gfx", label: "Графіка", Icon: FaDesktop },
  { id: "svc", label: "Сервіс", Icon: FaCloud },
];
let lastTab = "game";
const tabListeners = new Set<(t: string) => void>();
function openTab(t: string) {
  lastTab = t;
  tabListeners.forEach((f) => f(t));
}

function TabBar({ tab, setTab }: { tab: string; setTab: (t: string) => void }) {
  // два ряди по три: у ширину меню шість назв не вміщаються
  const rows = [TABS.slice(0, 3), TABS.slice(3)];
  return (
    <Focusable
      style={{ ...C.card, display: "flex", flexDirection: "column", gap: "4px", padding: "4px" }}
      flow-children="vertical"
    >
      {rows.map((row, ri) => (
        // вгору / вниз між рядами — на вкладку над / під поточною, а не на першу в ряду
        <Focusable
          key={ri}
          style={{ display: "flex", gap: "4px" }}
          flow-children="horizontal"
          navEntryPreferPosition={NavEntryPositionPreferences.MAINTAIN_X}
        >
          {row.map((t) => (
            <FButton
              key={t.id}
              onClick={() => setTab(t.id)}
              style={{
                flex: 1,
                minWidth: 0,
                padding: "8px 2px",
                lineHeight: "16px",
                fontSize: "12px",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                gap: "4px",
                whiteSpace: "nowrap",
                overflow: "hidden",
                textOverflow: "ellipsis",
                fontWeight: 700,
                borderRadius: "8px",
                background: tab === t.id ? C.grad : "transparent",
                boxShadow: tab === t.id ? C.glow : "none",
                color: tab === t.id ? "#fff" : C.dim.color,
              }}
            >
              <span style={{ display: "flex", justifyContent: "center", alignItems: "center", flex: "0 0 16px", height: "16px" }}>
                <t.Icon size={14} />
              </span>
              {t.label}
            </FButton>
          ))}
        </Focusable>
      ))}
    </Focusable>
  );
}

// ------------------------------------------------------------------ вибрана гра (спільна для вкладок)

// 0.99.5: одне джерело правди — гра з вкладки «Гра» (src/selection.ts). Усі вкладки й get_status діють на неї.

/** Компактний рядок «Гра: <назва>» нагорі вкладок FSR 4 / MAKO / Графіка: той самий вибір, що й на «Гра». */
function GameLine() {
  return <GamePicker line />;
}

/** Підпис глобального розділу. */
const ALL = "для всіх ігор";

// memo: статус оновлюється кожні 1,5 с — випадний список від цього не перемальовується
const GamePicker = memo(function GamePicker({ line = false }: { line?: boolean }) {
  const [games, setGames] = useState<Game[]>([]);
  const [state, setState] = useState<"load" | "ok" | "fail">("load");
  const appid = useSelected();
  const running = runningAppId();
  const load = () => {
    setState("load");
    listGames()
      .then((list) => {
        const ok = Array.isArray(list) ? list : [];
        setGames(ok);
        setState("ok");
        ok.forEach((g) => (gameNames[g.appid] = g.name));
        if (nothingSelected()) selectGame(running ?? ok[0]?.appid ?? null);
      })
      .catch(() => setState("fail"));
  };
  useEffect(load, []);
  const opts = useMemo(() => gamePickerOptions(games, running), [games, running]);
  const placeholder = games.length ? "Вибери гру" : state === "load" ? "Завантаження…" : state === "fail" ? "Не вдалося завантажити ігри" : "Немає ігор";
  return (
    <div style={{ margin: "6px 0" }}>
      <Select
        title="Вибери гру"
        prefix={line ? "Гра: " : undefined}
        options={opts}
        value={appid}
        placeholder={line && appid !== null ? gameTitle(appid) : placeholder}
        onPick={(v) => selectGame(Number(v))}
      />
      {!games.length && state !== "load" && (
        <>
          <Note>{state === "fail" ? "Бекенд не віддав список ігор" : "Steam-ігор не знайдено: встанови гру й натисни «Повторити»"}</Note>
          <FButton onClick={load} style={{ width: "100%", padding: "6px 0", borderRadius: "10px", fontSize: "13px", background: C.pill }}>
            Повторити
          </FButton>
        </>
      )}
    </div>
  );
});

// ------------------------------------------------------------------ параметри запуску

const MAKO_RUN = "~/.local/bin/mako-run";

function useLaunchOptions(appid: number | null) {
  const [opts, setOpts] = useState<string | null>(null);
  const seq = useRef(0);
  // перечитування після дії — старі параметри лишаються, доки не прийдуть нові: перемикачі,
  // що від них залежать, не зникають з-під фокуса геймпада
  const reload = () => {
    if (appid === null) return;
    const n = ++seq.current;
    readLaunchOptions(appid)
      .then((o) => n === seq.current && setOpts(o))
      .catch(() => n === seq.current && setOpts((cur) => cur ?? ""));
  };
  useEffect(() => {
    setOpts(null);                                       // інша гра — старі параметри не показуємо
    reload();
  }, [appid]);
  return [opts, reload] as const;
}

async function writeOpts(appid: number, next: string): Promise<boolean> {
  const ok = await writeLaunchOptions(appid, next);
  if (!ok) toaster.toast({ title: "AutoFPS", body: "Steam не зберіг параметри запуску" });
  return ok;
}

const makoRunPresent = callable<[], boolean>("mako_run_present");

/** MAKO видалено, а в параметрах запуску гри лишився mako-run — гра не запуститься. Кнопка прибирає
 *  лише лаунчер MAKO (AutoFPS і решта параметрів лишаються). */
function MakoRunWarning({ appid, opts, reload }: { appid: number; opts: string; reload: () => void }) {
  const [present, setPresent] = useState<boolean | null>(null);
  const [busy, act] = useAct();
  const has = /mako-run/.test(opts);
  useEffect(() => {
    if (!has) return;
    makoRunPresent()
      .then((v) => setPresent(v !== false))
      .catch(() => setPresent(null));                   // бекенд без цієї перевірки — мовчимо
  }, [has, appid]);
  if (!has || present !== false) return null;
  return (
    <div style={{ ...C.card, marginTop: "8px", borderLeft: `3px solid ${C.warn}` }}>
      <div style={{ fontSize: "13px", fontWeight: 700, color: C.warn }}>⚠ MAKO не встановлено, а гра запускається через нього</div>
      <div style={C.dim}>У параметрах запуску лишився mako-run — без MAKO гра може не запуститися. Прибери його (AutoFPS і решта параметрів лишаться)</div>
      <ActionButton
        disabled={!!busy}
        onClick={() =>
          act("Прибираю…", async () => {
            const cur = await readLaunchOptions(appid);
            if (!(await writeOpts(appid, removeMakoRun(cur)))) return;
            toaster.toast({ title: "AutoFPS", body: "mako-run прибрано з параметрів запуску" });
          }).finally(reload)
        }
      >
        {busy || "Прибрати mako-run з параметрів запуску"}
      </ActionButton>
    </div>
  );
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

function FpsSlider({ label, value, maxHz, vrr, onCommit }: { label: string; value: string; maxHz: number; vrr: boolean; onCommit: (m: string) => void }) {
  const { last } = fpsSpan(maxHz, vrr);
  const toPos = (m: string) => fpsToPos(m, maxHz, vrr);
  const toMode = (p: number) => fpsToMode(p, maxHz, vrr);
  const [pos, setPos] = useState(toPos(value));
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => setPos(toPos(value)), [value, maxHz, vrr]);
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);
  const mode = toMode(pos);
  const text = mode === "auto" ? "Авто" : mode === "vrr" ? "Без обмежень (VRR)" : `${mode} FPS`;
  return (
    <SliderField
      label={`${label}: ${text}`}
      description={mode === "auto" ? "Найвищий FPS, який гра тримає рівно (AutoFPS підбирає сам)" : undefined}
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
  wait: "почнеться з наступного запуску",
  user: "твої налаштування",
};

const AUDIO_OPTS = [
  { data: 0, label: "Звичайний" },
  { data: 30, label: "Буфер 30 мс" },
  { data: 50, label: "Буфер 50 мс" },
  { data: 60, label: "Буфер 60 мс" },
  { data: 90, label: "Буфер 90 мс" },
];

type Upd = (k: keyof Settings, v: unknown) => Promise<boolean>;

function GameTab({ st, update }: { st: Status; update: (key: keyof Settings, value: unknown) => Promise<boolean> }) {
  // 0.99.5: усе на цій вкладці — для вибраної гри (і коли запущена інша); running — вибрана гра запущена
  const appid = useSelected();
  const runningId = st.appid ? Number(st.appid) : null;
  const running = appid !== null && runningId === appid ? runningId : null;
  // стан від бекенда — саме для вибраної гри (після перемикання гри перший опит ще може бути про попередню)
  const stFor = appid !== null && (st.selected_appid == null || String(st.selected_appid) === String(appid));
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
  // ліміт FPS: своє значення гри або «як для всіх ігор» (загальний — у вкладці «Режим»)
  // загальний ліміт — з налаштувань (джерело правди; змінюється тут же, на першій сторінці)
  const allMode = !s[key] || s[key] === "same" ? s.mode : (s[key] as string);
  const [showGSlider, setShowGSlider] = useState(false);
  const stOwn = stFor && st.limit?.src === "game" ? st.limit.now : null;
  const [limPend, setLimPend] = useState<{ a: number; ac: boolean; m: string | null } | null>(null);
  useEffect(() => setLimPend(null), [appid, ac]);
  useEffect(() => {
    if (limPend && stFor && stOwn === limPend.m) setLimPend(null);   // бекенд уже повернув нове значення
  }, [stOwn, stFor]);
  const own = limPend && limPend.a === appid && limPend.ac === ac ? limPend.m : stOwn;
  const mode = own ?? allMode;
  const setLimit = async (m: string | null) => {
    if (appid === null) return;
    setLimPend({ a: appid, ac, m });
    const ok = await setGameLimit(String(appid), ac, m).catch(() => false);
    if (!ok) {
      setLimPend(null);
      toaster.toast({ title: "AutoFPS", body: "Ліміт гри не збережено — бекенд його не прийняв" });
    }
  };
  // тихий режим для гри (games.json quiet=off): «як для всіх» або «вимкнено для цієї гри»
  const [quietPend, setQuietPend] = useState<{ a: number; off: boolean } | null>(null);
  useEffect(() => setQuietPend(null), [appid]);
  const stQuietOff = stFor ? !!st.quiet?.game_off : null;
  useEffect(() => {
    if (quietPend && stQuietOff === quietPend.off) setQuietPend(null);
  }, [stQuietOff]);
  const quietOff = quietPend && quietPend.a === appid ? quietPend.off : !!stQuietOff;
  const t = stFor && (!st.tune || st.tune.appid === String(appid)) ? st.tune : null;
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
    } catch (e) {
      toastErr(e);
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
        try {
          const r = must(await hlxEnable(appid));
          done.push(`FSR 4 Lite (${r.route === "direct" ? "у грі вибери AMD FSR" : "у грі вибери DLSS або FSR"})`);
        } catch (e) {
          toastErr(e, "AutoFPS · FSR 4");
        }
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
    } catch (e) {
      toastErr(e);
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
  const simple = async (fn: () => Promise<boolean>, okText: string) => {
    setBusy(true);
    try {
      if (!(await fn())) throw new Error("гра вже не запущена або підбір іде");
      if (okText) toaster.toast({ title: "AutoFPS", body: okText });
    } catch (e) {
      toastErr(e);
    } finally {
      setBusy(false);
    }
  };
  let action: { text: string; run: () => void } | null = null;
  if (appid !== null && !dlo && enabled === false) action = { text: "Увімкнути AutoFPS", run: () => toggleAutofps(true) };
  else if (running && st.phase === "waiting")
    action = { text: "▶ Почати підбір", run: () => simple(startTuning, "Підбір почався — грай як звичайно ~30 с") };
  else if (running && !["idle", "waiting"].includes(st.phase))
    action = { text: "Переміряти FPS", run: () => simple(reprobe, "") };

  const footer = dlo
    ? "Цією грою керує Decky Launch Options"
    : running
      ? st.message
      : enabled
        ? "Готово: AutoFPS спрацює, щойно запустиш гру"
        : "";

  const QUIET_NAME: Record<string, string> = { off: "вимкнено", quiet: "Тихо", max_quiet: "Максимально тихо" };
  const quietAll = st.quiet?.mode ?? s.quiet ?? "max_quiet";
  return (
    <PanelSection>
      <Label>Вибрана гра</Label>
      <GamePicker />
      <GameCard appid={appid} running={!!running} enabled={enabled} />
      {runningId !== null && runningId !== appid && (
        <div style={{ ...C.card, marginTop: "8px", borderLeft: `3px solid ${C.warn}` }} data-testid="other-running">
          <div style={C.dim}>
            Зараз запущена {gameTitle(runningId)} — вибрано для налаштування: {appid !== null ? gameTitle(appid) : "вибраної гри"}
          </div>
          <FButton
            onClick={() => selectGame(runningId)}
            style={{ width: "100%", marginTop: "6px", padding: "6px 0", borderRadius: "10px", fontSize: "12px", background: C.pill }}
          >
            Показати запущену гру
          </FButton>
        </div>
      )}
      {appid !== null && stFor && <ProfileCard st={st} />}
      {appid !== null && stFor && <LastGameCard lg={st.last_game} />}

      {appid !== null && (
        <>
          <Label>Ліміт FPS · для всіх ігор · {ac ? "від зарядки" : "від батареї"}</Label>
          <Pills
            options={[...fpsPills, { id: "custom", label: fpsPills.some((p) => p.id === allMode) ? "…" : allMode }]}
            value={fpsPills.some((p) => p.id === allMode) ? allMode : "custom"}
            onPick={(m) => (m === "custom" ? setShowGSlider(!showGSlider) : update(key, m))}
          />
          {(showGSlider || !fpsPills.some((p) => p.id === allMode)) && (
            <PanelSectionRow>
              <FpsSlider label="Точний ліміт (усі ігри)" value={allMode} maxHz={st.device.max_hz} vrr={!!st.device.vrr} onCommit={(m) => update(key, m)} />
            </PanelSectionRow>
          )}
          <Label>Ліміт FPS · для цієї гри</Label>
          <PanelSectionRow>
            <AToggle
              label="Свій ліміт для цієї гри"
              description={own ? "Ця гра ігнорує загальний ліміт і йде зі своїм" : "Вимкнено — гра йде із загальним лімітом вище"}
              checked={!!own}
              onChange={(v) => (v ? !own && setLimit(allMode) : own && setLimit(null))}
            />
          </PanelSectionRow>
          {own && (
            <>
              <Pills
                options={[...fpsPills, { id: "custom", label: fpsPills.some((p) => p.id === own) ? "…" : own }]}
                value={fpsPills.some((p) => p.id === own) ? own : "custom"}
                onPick={(m) => (m === "custom" ? setShowSlider(!showSlider) : setLimit(m))}
              />
              {(showSlider || !fpsPills.some((p) => p.id === own)) && (
                <PanelSectionRow>
                  <FpsSlider label="Точний ліміт" value={own} maxHz={st.device.max_hz} vrr={!!st.device.vrr} onCommit={(m) => setLimit(m)} />
                </PanelSectionRow>
              )}
            </>
          )}
          <Note>
            {own
              ? `Діє ${fpsLabel(own)} — своє значення для цієї гри (${ac ? "від зарядки" : "від батареї"})`
              : `Діє ${fpsLabel(allMode)} — загальний ліміт для всіх ігор`}
          </Note>
          {own && /^\d+$/.test(own) && stFor && (st.limit?.low_opts?.length ?? 0) > 0 && (
            <LowFloor appid={String(appid)} own={own} limit={st.limit!} />
          )}
          {s.stable_mode && mode === "vrr" && <Note>Увімкнено «Стабільно й економно»: замість VRR діє рівний ліміт «Авто» і найнижче живлення, що його тримає</Note>}
        </>
      )}

      {comboShown && (
        <BigButton onClick={enableAll} disabled={busy}>
          {busy ? "Вмикаю…" : combo.fsrOk && !combo.fsr ? (makoRun ? "FSR 4 + MAKO FG" : "Увімкнути FSR 4") : "Увімкнути з MAKO FG"}
        </BigButton>
      )}
      {appid !== null && opts !== null && <MakoRunWarning appid={appid} opts={opts} reload={reloadOpts} />}
      {appid !== null && combo && (
        <Note>
          {[enabled ? "✓ AutoFPS" : "AutoFPS ✗", makoOn ? "✓ MAKO FG" : "MAKO ✗", combo.fsr ? "✓ FSR 4 Lite" : combo.fsrOk ? "FSR 4 ✗" : "FSR 4 недоступний"].join(" · ")}
        </Note>
      )}
      {action && <BigButton onClick={action.run} disabled={busy}>{action.text}</BigButton>}
      <FooterNote text={footer} ok={!dlo} />
      {running && st.smooth && <Note>{smoothText(st.smooth)}</Note>}
      {running && st.fg_advice && <Note>{st.fg_advice}</Note>}
      {t && s.autotune && (
        <Note>
          Графіка: {[TUNE_STATE[t.state] ?? t.state, t.bound === "cpu" ? "упор у процесор" : t.bound === "gpu" ? "упор у відеокарту" : "", t.summary]
            .filter(Boolean)
            .join(" · ")}
        </Note>
      )}

      {appid !== null && st.quiet && stFor && (
        <>
          <Label>Тихий режим для цієї гри</Label>
          <Pills
            small
            options={[
              { id: "all", label: `Як для всіх ігор (${QUIET_NAME[quietAll] ?? quietAll})` },
              { id: "off", label: "Вимкнено для цієї гри" },
            ]}
            value={quietOff ? "off" : "all"}
            onPick={async (v) => {
              const off = v === "off";
              if (off === quietOff) return;
              setQuietPend({ a: appid, off });
              const ok = await setGameQuiet(String(appid), !off).catch(() => false);
              if (!ok) setQuietPend(null);
              toaster.toast({ title: "AutoFPS", body: ok ? (off ? "Тихий режим для цієї гри вимкнено" : "Тихий режим для цієї гри — як для всіх ігор") : "Не вдалося змінити" });
            }}
          />
          <Note>
            {quietOff
              ? "Для цієї гри тихий режим вимкнено: живлення й графіка — як без нього, роздільність — рідна (з наступного запуску)"
              : quietAll === "off"
                ? "Тихий режим вимкнено для всіх ігор (вкладка «Режим»)"
                : `Діє тихий режим «${QUIET_NAME[quietAll]}» з вкладки «Режим»${running && st.quiet.res_note ? ` · ${st.quiet.res_note}` : running && st.quiet.res ? ` · гра йде в ${st.quiet.res}` : ""}${running && st.quiet.ceil ? ` · стеля: ${st.quiet.ceil}` : ""}`}
          </Note>
        </>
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
              <Note>Тріщить звук (напр. під час стрільби)? Більший буфер прибирає тріск, але звук трохи запізнюється. З наступного запуску гри{audio.known ? ". Для цієї гри буфер увімкнено заздалегідь" : ""}</Note>
            </>
          )}
          <Note>
            Для всіх ігор живлення, тихий режим і ліміти FPS змінюй у «Режимі». Підбір графіки, Чиста картинка, UE5 твік,
            пропуск заставок і винятки для гри — у «Графіці».
          </Note>
          {enabled && (
            <FButton
              onClick={() => toggleAutofps(false)}
              disabled={busy}
              style={{ marginTop: "8px", width: "100%", padding: "6px 0", background: "transparent", color: C.dim.color, fontSize: "12px" }}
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

function FsrTab({ st: status, update }: { st: Status; update: (key: keyof Settings, value: unknown) => Promise<boolean> }) {
  const appid = useSelected();
  const [st, setSt] = useState<HlxStatus | null>(null);
  const [loadErr, setLoadErr] = useState("");
  const [busy, setBusy] = useState("");
  const seq = useRef(0);
  // перечитування після дії — старий стан лишається (кнопка FSR 4 не зникає з-під фокуса)
  const load = () => {
    const n = ++seq.current;
    hlxStatus(appid)
      .then((r) => {
        if (n !== seq.current) return;
        setSt(r);
        setLoadErr("");
      })
      .catch((e) => n === seq.current && setLoadErr(errText(e)));
  };
  useEffect(() => {
    setSt(null);                                        // інша гра — без старого стану
    setLoadErr("");
    load();
  }, [appid]);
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
  const run = async (label: string, fn: () => Promise<void>) => {
    if (busy) return;
    setBusy(label);
    try {
      await fn();
    } catch (e) {
      toastErr(e, "AutoFPS · FSR 4");
    } finally {
      setBusy("");
      load();
    }
  };
  const disable = () =>
    run("Прибираю з гри…", async () => {
      if (appid === null) return;
      must(await hlxDisable(appid));
      toaster.toast({ title: "AutoFPS", body: "FSR 4 прибрано, оригінальні файли гри повернуто" });
    });

  let title = loadErr && !g ? "Не вдалося перевірити гру" : "Перевіряю гру…";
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
      title = "Тут уже є FSR 4 від HelixSR";
      desc = "У грі вже стоїть FSR 4 від HelixSR, поставлений вручну. AutoFPS поверне оригінальні файли й поставить свій FSR 4 Lite — з оновленнями й вимкненням однією кнопкою.";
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
            ? "Гра на Vulkan: FSR 4 Lite працює через міст OptiScaler (експеримент, коштує трохи FPS — порівняй з FSR 3.1 гри). Якщо гра не запуститься, вимкни FSR 4 тут"
            : "У грі є DLSS або XeSS: AutoFPS поставить OptiScaler, і замість DLSS працюватиме FSR 4 Lite. Оригінальні файли зберігаються.";
    }
  }

  const ver = st?.installed
    ? `HLX FSR 4 Lite ${st.installed}${st.installed_verified === false ? " · не перевірена AutoFPS" : ""}`
    : "HLX FSR 4 Lite ще не завантажено";
  return (
    <>
      <PanelSection title="FSR 4 для цієї гри">
        <GameLine />
        <div style={C.card}>
          <div style={C.heading}>{appid === null ? "Вибери гру" : title}</div>
          {appid !== null && <div style={{ ...C.dim, whiteSpace: "pre-line" }}>{desc || (loadErr && !g ? loadErr : "")}</div>}
        </div>
        {appid !== null && loadErr && !g && (
          <PanelSectionRow>
            <ActionButton onClick={() => load()}>Повторити</ActionButton>
          </PanelSectionRow>
        )}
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
          <>
            <Label>Режим апскейлера · для цієї гри</Label>
            <Select
              title="Режим апскейлера для цієї гри"
              placeholder="Як для всіх ігор"
              options={[{ data: "all", label: `Як для всіх ігор (${upLabel(status.settings.upscale_mode ?? "game")})` }, ...UPSCALE]}
              value={g.ratio_mode || "all"}
              onPick={(m) =>
                run("…", async () => {
                  const r = must(await hlxSetMode(appid, m === "all" ? null : m));
                  toaster.toast({
                    title: "AutoFPS",
                    body: r.next_launch
                      ? "Збережено. Гра зараз працює з попереднім режимом — новий діятиме, коли перезапустиш гру"
                      : "Режим апскейлера — з наступного запуску гри",
                  });
                })
              }
            />
            <Note>
              {`Замінює пресет DLSS / FSR / XeSS, вибраний у меню гри, — навіть якщо потрібного там немає. Діє: ${upLabel(g.mode_eff ?? "game")}`}
              {(g.mode_eff ?? "game") === "game" && (g.ratio ?? 0) > 0 ? ` · зараз рендер ${Math.round(100 / (g.ratio ?? 1))} % (підбирає AutoFPS)` : ""}
              {". З наступного запуску"}
            </Note>
          </>
        )}
        {appid !== null && g && g.enabled && g.route === "scaler" && (
          <PanelSectionRow>
            <AToggle
              label="Менша затримка (обмежувач OptiScaler)"
              description={
                "Експеримент: кадри обмежує OptiScaler на початку кадру (як NVIDIA Reflex), тож керування відгукується швидше. " +
                (g.ll_base ? `Ліміт цього запуску: ${g.ll_base} FPS гри. ` : "Потрібен фіксований ліміт FPS (не «Авто» і не VRR). ") +
                "З наступного запуску гри. Якщо в грі немає Reflex, виграшу не буде — вимкни"
              }
              checked={!!g.ll}
              disabled={!!busy}
              onChange={(v: boolean) =>
                run("…", async () => {
                  const r = must(await hlxSetLl(appid, v));
                  toaster.toast({ title: "AutoFPS", body: v ? `Обмежувач OptiScaler — з наступного запуску${r.base ? ` (${r.base} FPS)` : " (постав фіксований ліміт FPS)"}` : "Обмежувач OptiScaler вимкнено" });
                })
              }
            />
          </PanelSectionRow>
        )}
      </PanelSection>
      <PanelSection title={`Режим апскейлера · ${ALL}`}>
        <Select
          title="Режим апскейлера для всіх ігор"
          placeholder="Як вибрала гра"
          options={UPSCALE}
          value={status.settings.upscale_mode ?? "game"}
          onPick={(m) => void update("upscale_mode", m).then((ok) => ok && toaster.toast({ title: "AutoFPS", body: `${upLabel(m)} — для всіх ігор з FSR 4 через OptiScaler, з наступного запуску` }))}
        />
        <Note>
          Ставить пресет апскейлера в усіх іграх з FSR 4 Lite через OptiScaler — замість вибраного в меню гри. «Як вибрала гра» —
          не втручається. Для окремої гри можна вибрати інший режим вище
        </Note>
      </PanelSection>

      <PanelSection title={`Версія FSR 4 Lite · ${ALL}`}>
        <div style={C.card}>
          <div style={{ fontSize: "13px" }}>{ver}</div>
          <div style={C.dim}>
            {st?.update && st.latest ? `Доступна ${st.latest}${st.verified ? "" : " (ще не перевірена AutoFPS)"}` : st?.latest ? "Актуальна версія" : st?.check_error ? `Перевірка: ${st.check_error}` : "FSR 4.1.2 Lite від HelixSR — для графіки AMD без апаратного FSR 4 (як у Legion Go S)"}
          </div>
          {st?.installed && st.installed_verified === false && (
            <div style={{ ...C.dim, color: C.warn }}>
              ⚠ Ця версія не перевірена AutoFPS{st.verified_version ? ` (перевірена — ${st.verified_version})` : ""}: можливі падіння чи артефакти в окремих іграх
            </div>
          )}
        </div>
        {st?.update && (
          <PanelSectionRow>
            <ActionButton
              disabled={!!busy}
              danger={!st.verified}
              description={
                st.verified
                  ? undefined
                  : `Версію ${st.latest} AutoFPS ще не перевірив${st.verified_version ? ` (перевірена — ${st.verified_version})` : ""}. Вона може працювати гірше або ламати окремі ігри — оновлюй, лише якщо готовий перевірити сам`
              }
              onClick={() =>
                run("Завантажую оновлення (~300 МБ)…", async () => {
                  const r = must(await hlxUpdate());
                  toaster.toast({ title: "AutoFPS", body: `HLX FSR 4 Lite ${r.version}: ігри оновляться при наступному запуску` });
                })
              }
            >
              {busy || `Оновити до ${st.latest}${st.verified ? "" : " (не перевірена AutoFPS)"}`}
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
  cfg, resp, profile, profLabel, editMode, setEditMode, set, slide, reload, noDeck, capByAutofps,
}: {
  cfg: MakoCfg; resp: MakoProfileResp; profile: string; profLabel: string; editMode: string;
  setEditMode: (m: string) => void; set: (c: MakoCfg) => Promise<void>; slide: (c: MakoCfg) => void; reload: () => void;
  /** «Вимикати режим Steam Deck в іграх» з вкладки «Режим» — одне джерело правди */
  noDeck: boolean;
  /** ліміт справжніх кадрів зараз веде AutoFPS (limit_via === "mako") */
  capByAutofps: boolean;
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
            description="Різні налаштування від батареї й від зарядки — MAKO перемикає їх сам"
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
      <Focusable style={{ display: "flex", flexDirection: "column", gap: "6px", marginTop: "6px" }} flow-children="vertical">
        <Pills small maintainX options={MAKO_GROUPS.slice(0, 4).map((g) => ({ id: g.id, label: g.label }))} value={group} onPick={setGroup} />
        <Pills small maintainX options={MAKO_GROUPS.slice(4).map((g) => ({ id: g.id, label: g.label }))} value={group} onPick={setGroup} />
      </Focusable>

      {group === "fg" && (
        <>
          {T("frame_generation_provisioned", "Генерація кадрів" + R, "Генерація кадрів MAKO вмикається при запуску гри. Вимкни, якщо потрібні лише масштабування чи шейдери")}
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
              {T("adaptive", "Адаптивна генерація", "Генерує стільки кадрів, скільки треба до цілі. Тоді AutoFPS обмежує кадри гри іншим способом — з наступного запуску")}
              {cfg.adaptive ? (
                <>
                  {T("adaptive_auto_base_fps_cap", "Дробовий адаптивний", "Увімкнено: справжні кадри — гнучка частка цілі. Вимкнено: «стабільна база», старт з половини цілі", {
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
              <Note>Ліміт справжніх кадрів AutoFPS ставить сам: під час гри — у «Інше» → «Ліміт справжніх кадрів», після гри повертає як було. Вручну його не змінюй</Note>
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
              {T("scaling_supersampling", "Суперсемплінг", "Дозволити роздільність вище за вихідну: якісніше, але важче")}
              {S("scaling_factor", "Коефіцієнт", 1, 2, 0.1, { round: 1, fmt: (v) => `×${v.toFixed(1)}` })}
              {(ultra ? "mako" : cfg.scaling_method) !== "native" && S("scaling_sharpness", "Різкість", 0, 1, 0.01, { round: 2, fmt: (v) => v.toFixed(2) })}
            </>
          )}
        </>
      )}

      {group === "perf" && (
        <>
          {T("anti_lag", "Anti-Lag (експеримент)" + R, "Менша затримка керування в іграх на DirectX")}
          {T("disable_steam_overlay", "Вимкнути оверлей Steam" + R)}
          {T("ultra_performance", "Ультра-швидкодія" + R, "Найменше навантаження: легша модель і грубіший розрахунок руху", {
            patch: (v) => ({ ultra_performance: v, flow_scale: v ? (mako ? 0.6 : 0.7) : 0.8, performance_mode: v }),
          })}
          {S("flow_scale", "Роздільність руху (flow scale)", 0.25, 1, 0.05, { round: 2, fmt: (v) => v.toFixed(2), disabled: ultra, description: "Менше — швидше, але більше артефактів" })}
          {P("Запас GPU", [
            { id: "0", label: "Вимк." }, { id: "5", label: "5 %" }, { id: "10", label: "10 %" }, { id: "15", label: "15 %" }, { id: "20", label: "20 %" },
          ], String(cfg.gpu_headroom_percent ?? 0), (v) => set(v === "0" ? { gpu_headroom_percent: 0 } : { gpu_headroom_percent: Number(v), dynamic_cadence_recovery: false }))}
          {T("allow_fp16", "FP16" + R, "Швидші обчислення з нижчою точністю (для всіх профілів). Вимкни, якщо з'являться артефакти")}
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
          {T("dynamic_cadence_recovery", "Відновлення ритму", "Для ігор, що самі перемикають свій FPS. Вимикає дробовий режим, ліміт справжніх кадрів і запас GPU — AutoFPS тоді обмежує кадри іншим способом", {
            patch: (v) => (v ? { dynamic_cadence_recovery: true, adaptive_auto_base_fps_cap: false, adaptive_fractional_real_frame_priority: "auto", base_fps_cap: 0, gpu_headroom_percent: 0 } : { dynamic_cadence_recovery: false }),
          })}
          {cfg.dynamic_cadence_recovery &&
            P("Інтервал перевірки", ["0.25", "0.5", "1", "2", "3"].map((x) => ({ id: x, label: `${x} с` })),
              String(Number(cfg.dynamic_cadence_probe_interval_seconds ?? 2)), (v) => set({ dynamic_cadence_probe_interval_seconds: Number(v) }))}
          {T("gamescope_wsi_compatibility", "Шар Gamescope WSI" + R)}
          {T("swapchain_image_count_compatibility", "Мінімум буферів гри" + R, "Лишити грі стільки буферів кадрів, скільки вона просить")}
          {T("mailbox_presentation_compatibility", "Показ через MAILBOX" + R, "Інший спосіб показу кадрів — для ігор з ривками")}
          {/* 1.0: одне джерело правди — налаштування AutoFPS у «Режим»; тут лише стан і посилання */}
          <div style={{ ...C.card, margin: "6px 0" }}>
            <div style={{ fontSize: "13px", fontWeight: 700 }}>Режим Steam Deck в іграх: {noDeck ? "вимкнено (ігри бачать звичайний ПК)" : "як у Steam"}</div>
            <div style={C.dim}>Цим керує AutoFPS — вкладка «Режим» → «Додатково» → «Вимикати режим Steam Deck в іграх»{cfg.disable_steamdeck_mode ? ". У цьому профілі MAKO він теж вимкнений — дубль можна прибрати" : ""}</div>
            <Focusable style={{ display: "flex", gap: "6px", marginTop: "6px" }} flow-children="horizontal">
              <FButton onClick={() => openTab("mode")} style={{ flex: 1, minWidth: 0, padding: "6px 0", borderRadius: "10px", fontSize: "12px", background: C.pill }}>
                Відкрити «Режим»
              </FButton>
              {!!cfg.disable_steamdeck_mode && (
                <FButton onClick={() => set({ disable_steamdeck_mode: false })} style={{ flex: 1, minWidth: 0, padding: "6px 0", borderRadius: "10px", fontSize: "12px", background: C.pill }}>
                  Прибрати дубль у MAKO
                </FButton>
              )}
            </Focusable>
          </div>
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
                description="Ефекти поверх гри: різкість, кольори, згладжування. Вимикає MangoHud від MAKO"
                checked={layer === "vkbasalt"}
                onChange={(v: boolean) => set({ external_vulkan_layer: v ? "vkbasalt" : "" })}
              />
            </PanelSectionRow>
          )}
          {layer === "vkbasalt" && (
            <>
              <div style={{ ...C.dim, margin: "8px 0 4px" }}>Ефекти (порядок — як вмикаєш){effects.length ? `: ${effects.length}` : ""}</div>
              {/* ряди по три: вліво / вправо — у ряду, вгору / вниз — на ефект над / під поточним */}
              <Focusable style={{ display: "flex", flexDirection: "column", gap: "6px" }} flow-children="vertical">
                {Array.from({ length: Math.ceil(VKB_EFFECTS.length / 3) }, (_, r) => VKB_EFFECTS.slice(r * 3, r * 3 + 3)).map((row, r) => (
                  <Focusable key={r} style={{ display: "flex", gap: "6px" }} flow-children="horizontal" navEntryPreferPosition={NavEntryPositionPreferences.MAINTAIN_X}>
                    {row.map(([id, label]) => {
                      const i = effects.indexOf(id);
                      return (
                        <FButton
                          key={id}
                          onClick={() => toggleEffect(id)}
                          style={{
                            flex: "1 1 0", minWidth: 0, padding: "6px 2px", borderRadius: "10px", fontSize: "12px", fontWeight: 700,
                            background: i >= 0 ? C.accent : C.pill, color: i >= 0 ? "#fff" : "#dfe6ef",
                          }}
                        >
                          {i >= 0 ? `${i + 1}. ` : ""}{label}
                        </FButton>
                      );
                    })}
                  </Focusable>
                ))}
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
            disabled: capByAutofps || cfg.frame_generation_enabled === false || (cfg.adaptive && cfg.adaptive_auto_base_fps_cap !== false) || fractional,
            patch: (v) => ({ base_fps_cap: v, adaptive_fractional_real_frame_priority: "auto", dynamic_cadence_recovery: false }),
            description: capByAutofps
              ? "Зараз цей ліміт веде AutoFPS (ліміт FPS гри) — після гри він поверне як було"
              : "Під час гри сюди пише свій ліміт AutoFPS і після гри повертає. Вручну не змінюй",
          })}
          {T("frame_generation_refresh_threshold", "Пауза генерації на низькій частоті", "Не генерувати, коли частота екрана нижча за поріг", {
            patch: (v) => ({ frame_generation_refresh_threshold: v ? 60 : 0 }),
          })}
          {Number(cfg.frame_generation_refresh_threshold ?? 0) > 0 && S("frame_generation_refresh_threshold", "Поріг", 30, 240, 1, { fmt: (v) => `${v} Гц` })}
          <PanelSectionRow>
            <AToggle
              label={"MangoHud від MAKO" + R}
              description="Показати лічильник MangoHud (AutoFPS і так запускає прихований — для замірів). Вимикає шейдери vkBasalt"
              checked={layer === "mangohud"}
              onChange={(v: boolean) => set({ external_vulkan_layer: v ? "mangohud" : "" })}
            />
          </PanelSectionRow>
          {layer === "mangohud" && T("mangohud_count_real_frames", "MangoHud: лише справжні кадри" + R)}
          {T("disable_mako", "Не завантажувати MAKO" + R, "Діагностика: ігри з цим профілем запускаються без MAKO, доки не вимкнеш")}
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

function MakoTab({ st }: { st: Status }) {
  const appid = useSelected();
  const [info, setInfo] = useState<MakoInfo | null>(null);
  const [infoErr, setInfoErr] = useState("");
  const [inst, setInst] = useState<MakoInstall | null>(null);
  const [profile, setProfile] = useState("mako");
  const [profLabel, setProfLabel] = useState("Default");
  const [resp, setResp] = useState<MakoProfileResp | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const [opts, reloadOpts] = useLaunchOptions(appid);
  const [editMode, setEditMode] = useState("");          // "" — поточне живлення; shared / handheld / docked
  // 0.99.5: профіль MAKO вибраної гри — власний (лише ця гра) чи спільний Default (усі ігри без власного)
  const [own, setOwn] = useState<boolean | null>(null);
  useEffect(() => {
    setOwn(null);
  }, [appid]);

  const cfgSeq = useRef(0);
  const loadCfg = async () => {
    const n = ++cfgSeq.current;
    try {
      const pr = await makoCall<{ current_profile: string; profile_details: { profile_name: string; display_name: string; steam_app_id: string | number | null }[] }>("get_profiles");
      const mine = pr.profile_details?.find((p) => appid !== null && String(p.steam_app_id) === String(appid));
      const name = mine?.profile_name ?? pr.profile_details?.find((p) => p.profile_name === "mako")?.profile_name ?? pr.current_profile;
      const cfgResp = await makoCall<MakoProfileResp>("get_profile_config", name, editMode);
      const inst = await makoCall<MakoInstall>("check_mako_installed");
      if (n !== cfgSeq.current) return;          // уже вибрано іншу гру
      setProfile(name);
      setOwn(!!mine);
      setProfLabel(mine ? `«${mine.display_name}» · лише ця гра` : `Default · ${ALL}`);
      setResp(cfgResp);
      setInst(inst);
      setErr("");
    } catch (e) {
      if (n !== cfgSeq.current) return;
      setErr("MAKO не відповідає — плагін вимкнено або не встановлено");
      setResp(null);
    }
  };
  // MAKO створює профіль гри (capture_game_profile), лише коли бачить її процес — тобто під час гри
  const canCapture = appid !== null && (runningAppId() === appid || (st.appid != null && Number(st.appid) === appid));
  const capture = async () => {
    if (appid === null || busy || !canCapture) return;
    setBusy("Створюю профіль гри…");
    try {
      const src = profile;
      const r = await makoCall<{ success: boolean; profile_name?: string; message?: string; error?: string }>("capture_game_profile", String(appid), gameTitle(appid), src);
      if (!r?.success || !r.profile_name) throw new Error(r?.error || "MAKO не створив профіль");
      await makoCapClone(src, r.profile_name).catch(() => false);   // тимчасовий ліміт AutoFPS у копії теж повернеться
      toaster.toast({
        title: "MAKO",
        body: /created/i.test(r.message ?? "")
          ? `Профіль «${r.profile_name}» — лише для ${gameTitle(appid)} (копія Default). Далі налаштування MAKO змінюють лише цю гру`
          : `MAKO прив'язав до гри наявний профіль «${r.profile_name}»`,
      });
    } catch (e) {
      toastErr(e, "MAKO");
    } finally {
      setBusy("");
      loadCfg();
    }
  };
  const loadInfo = (force = false) =>
    makoStatus(force)
      .then((r) => {
        setInfo(r);
        setInfoErr("");
      })
      .catch((e) => setInfoErr(errText(e)));
  useEffect(() => {
    loadInfo();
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
      toastErr(e, "MAKO");
    } finally {
      setBusy("");
    }
  };

  const toggleGame = async (on: boolean) => {
    if (appid === null || busy) return;
    setBusy(on ? "Вмикаю MAKO…" : "Вимикаю MAKO…");
    try {
      let launcher = MAKO_RUN;
      try {
        const lo = await makoCall<{ launch_option?: string }>("get_launch_option");
        const m = (lo?.launch_option ?? "").match(/^(\S*mako-run)\b/);
        if (m) launcher = m[1];                    // той самий запис, що ставить сам MAKO
      } catch {
        /* MAKO не відповів — стандартний шлях */
      }
      const cur = await readLaunchOptions(appid);
      const ok = await writeOpts(appid, on ? addWrapper(setMakoDisabled(cur, false), launcher) : setMakoDisabled(cur, true));
      if (ok) {
        if (on) {
          await setGameEnabled(appid, true);
          await setSetting("fg_tool", "mako");
        }
        toaster.toast({ title: "AutoFPS", body: on ? "MAKO + AutoFPS — з наступного запуску гри" : "MAKO для цієї гри вимкнено" });
      }
    } catch (e) {
      toastErr(e);
    } finally {
      setBusy("");
      reloadOpts();
    }
  };

  const notInstalled = info && !info.installed;
  const rendererOld = inst?.engine_update_required;
  // встановлення й оновлення MAKO: коли MAKO не встановлено — нагорі (без нього решта неактивна), інакше — внизу
  const pluginSec = (
      <PanelSection title={`Плагін MAKO · ${ALL}`}>
        <div style={C.card}>
          <div style={C.heading}>
            {notInstalled ? "MAKO не встановлено" : !info && infoErr ? "MAKO: стан не перевірено" : `MAKO ${info?.plugin ?? "…"}${info?.update ? ` · доступна ${info.latest}` : ""}`}
          </div>
          <div style={C.dim}>
            {notInstalled
              ? "Генерація кадрів MAKO для SteamOS: більше кадрів на екрані"
              : !info && infoErr
                ? `AutoFPS не зміг перевірити MAKO: ${infoErr}`
                : !info
                  ? "Перевіряю…"
                  : rendererOld
                    ? `Рендерер ${inst?.installed_engine_version ?? "?"} — потрібно ${inst?.expected_engine_version}`
                    : info.update
                      ? "Налаштування й профілі збережуться"
                      : info.check_error
                        ? `Нові версії не перевірено: ${info.check_error}`
                        : `Рендерер ${inst?.installed_engine_version ?? info.renderer ?? "невідомий"} · актуальна версія`}
          </div>
        </div>
        {!info && infoErr && (
          <PanelSectionRow>
            <ActionButton onClick={() => loadInfo(true)}>Повторити</ActionButton>
          </PanelSectionRow>
        )}
        {(notInstalled || info?.update) && info?.url && !info.sha256 && (
          <Note>GitHub не дав контрольну суму релізу, тому AutoFPS його не ставить — онови MAKO через магазин Decky</Note>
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
                  toaster.toast({ title: "MAKO", body: r?.success ? r.message ?? "Рендерер встановлено" : `Не вдалося: ${r?.error ?? "MAKO не відповів"}` });
                } catch (e) {
                  toastErr(e, "MAKO");
                } finally {
                  setBusy("");
                  loadCfg();
                }
              }}
            >
              {busy || "Встановити рендерер MAKO"}
            </ActionButton>
          </PanelSectionRow>
        )}
      </PanelSection>
  );
  return (
    <>
      {notInstalled && pluginSec}
      <PanelSection title="MAKO для цієї гри">
        <GameLine />
        {appid !== null && opts !== null && (
          <PanelSectionRow>
            <AToggle
              label="MAKO + AutoFPS"
              description={hasMako(opts) ? "Параметри запуску: " + opts : "Додасть MAKO й AutoFPS у параметри запуску гри. З наступного запуску"}
              checked={hasMako(opts)}
              disabled={!!notInstalled || !!busy}
              onChange={toggleGame}
            />
          </PanelSectionRow>
        )}
        {appid !== null && opts !== null && <MakoRunWarning appid={appid} opts={opts} reload={reloadOpts} />}
        {appid !== null && cfg && own !== null && (
          <div style={{ ...C.card, marginTop: "8px", borderLeft: `3px solid ${own ? C.ok : C.warn}` }} data-testid="mako-profile">
            <div style={{ fontSize: "13px", fontWeight: 700 }}>
              {own ? `Профіль MAKO ${profLabel.split(" · ")[0]} — лише для цієї гри` : "Профіль MAKO Default — спільний для всіх ігор"}
            </div>
            <div style={C.dim}>
              {own
                ? "Налаштування MAKO нижче змінюють лише цю гру"
                : "Налаштування MAKO нижче — це профіль Default: діють на всі ігри без власного профілю"}
            </div>
            {!own && (
              <>
                <ActionButton disabled={!!busy || !canCapture} onClick={capture}>
                  {busy || "Окремий профіль для цієї гри"}
                </ActionButton>
                {!canCapture && <Note>Окремий профіль MAKO створює лише під час гри: запусти гру й натисни тут</Note>}
              </>
            )}
          </div>
        )}
      </PanelSection>

      {cfg && (
        <MakoSettings
          cfg={cfg} resp={resp!} profile={profile} profLabel={profLabel} editMode={editMode} setEditMode={setEditMode}
          set={set} slide={slide} reload={loadCfg} noDeck={st.settings.no_deck_mode ?? true} capByAutofps={st.limit_via === "mako"}
        />
      )}
      {err && !notInstalled && <Note>{err}</Note>}

      {!notInstalled && pluginSec}
    </>
  );
}

// ------------------------------------------------------------------ вкладки «Режим», «Графіка», «Сервіс»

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
            await Promise.resolve(SteamClient.Apps.SetAppResolutionOverride(appid, v));   // може бути проміс
            setRes(v);
            await setGameResolution(appid, v);
          } catch (e) {
            toaster.toast({ title: "AutoFPS", body: `Steam не змінив роздільність: ${String(e)}` });
          }
        }}
      />
      <Note>{RES_16_10.find((r) => idOf(r) === sel)?.label} — гра запуститься так з наступного запуску. Нижче — більше FPS і менше нагріву, але м'якша картинка</Note>
    </>
  );
}

function HealthPanel({ appid }: { appid: string | null }) {
  const [items, setItems] = useState<HealthItem[] | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    try {
      const r = await health(appid);
      setItems(Array.isArray(r) ? r : []);
      setErr("");
    } catch (e) {
      setErr(errText(e));                                // старі результати лишаються
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    run();
  }, [appid]);
  const bad = (items ?? []).filter((i) => i.level !== "ok");
  return (
    <PanelSection title={appid ? `Самоперевірка · ${gameTitle(Number(appid))}` : "Самоперевірка"}>
      {err && <Note><span style={{ color: C.warn }}>Самоперевірка не вдалася: {err}</span></Note>}
      {items && !err && bad.length === 0 && <Note>✓ Усе гаразд ({items.length} перевірок)</Note>}
      {bad.map((it) => (
        <div key={it.id} style={{ ...C.card, marginBottom: "6px" }}>
          <div style={{ fontSize: "13px", color: it.level === "error" ? "#ff6b6b" : C.warn }}>{it.title}</div>
          <div style={C.dim}>{it.detail}</div>
          {it.fix && !it.fix.startsWith("wrapper:") && (
            <ActionButton
              disabled={busy}
              onClick={async () => {
                const r = await safe(() => healthFix(it.fix!));
                if (r) toaster.toast({ title: "AutoFPS", body: r.message });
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
    <PanelSection title={`Звук · ${ALL}`}>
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
                if (typeof r?.boost === "number") setBoost(r.boost);
                toaster.toast({ title: "AutoFPS", body: r.ok ? (r.boost ? `Динаміки +${r.boost} дБ` : "Підсилення вимкнено") : `Не вдалося: ${r.error}` });
              } catch (e) {
                toaster.toast({ title: "AutoFPS", body: `Не вдалося: ${String(e)}` });
              } finally {
                setBusy(false);
              }
            }}
          />
          <Note>
            Лише вбудовані динаміки: гучніше, з м'яким обмежувачем (без хрипу на вибухах), чутно й на малій гучності.
            Навушники, HDMI і Bluetooth — без змін. Почни з +6; +12 — найгучніше, але на повній гучності можливі
            спотворення й нагрів динаміків
          </Note>
        </>
      )}
      {awake !== null && (
        <PanelSectionRow>
          <AToggle
            label="Динаміки без клацань"
            description="Динаміки й навушники консолі не «засинають» у тиші — звук починається без клацання. Трохи більше споживання. Перемикай, коли гра закрита"
            checked={awake}
            disabled={busy}
            onChange={async (v: boolean) => {
              setBusy(true);
              try {
                const r = must(await setSpeakersAwake(v));
                setAwake(!!r.on);
              } catch (e) {
                toastErr(e);
              } finally {
                setBusy(false);
              }
            }}
          />
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <ActionButton
          disabled={busy}
          description="Якщо звук хрипить чи зник (напр. після сну). Лише коли гра закрита"
          onClick={async () => {
            setBusy(true);
            try {
              must(await restartAudio());
              toaster.toast({ title: "AutoFPS", body: "Звук перезапущено" });
            } catch (e) {
              toastErr(e);
            } finally {
              setBusy(false);
            }
          }}
        >
          Перезапустити звук
        </ActionButton>
      </PanelSectionRow>
    </PanelSection>
  );
}



/** «Повернути всі ігри як було» (два натискання): лише файли ігор; повне прибирання — «Підготувати до видалення». */
function RevertAllButton() {
  const [armed, setArmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<RevertResp | null>(null);
  const t = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(t.current), []);
  return (
    <>
    <PanelSectionRow>
      <ActionButton
        danger
        disabled={busy}
        description="Прибирає з усіх ігор те, що туди додав AutoFPS: FSR 4 Lite, твіки Unreal і Unity, пропуск заставок, 1440×900 тихого режиму. Графіка незапущених ігор стає оригінальною одразу, запущеної — після того, як її закриєш. Налаштування AutoFPS лишаються. Перед видаленням плагіна — краще «Підготувати до видалення» нижче"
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
            if (!r || typeof r !== "object") throw new Error("бекенд не відповів");
            setRes(r);
            toaster.toast({
              title: "AutoFPS: ігри повернуто",
              body: `Змін прибрано: ${r.done ?? 0}.` + (r.skipped?.length ? ` Пропущено: ${r.skipped.length}.` : "") +
                (r.errors?.length ? ` Помилок: ${r.errors.length} — подробиці у «Сервіс»` : ""),
            });
          } catch (e) {
            toastErr(e);
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? "Повертаю…" : armed ? "⚠ Точно? Натисни ще раз" : "Повернути всі ігри як було"}
      </ActionButton>
    </PanelSectionRow>
    {res && (
      <div style={{ ...C.card, marginBottom: "6px" }} data-testid="revert-summary">
        {(res.done_list ?? []).map((d, i) => (
          <div key={`d${i}`} style={{ ...C.dim, color: C.ok }}>✓ {d}</div>
        ))}
        {!res.done_list?.length && <div style={C.dim}>Змін прибрано: {res.done ?? 0}</div>}
        {(res.skipped ?? []).map((d, i) => (
          <div key={`s${i}`} style={C.dim}>• Пропущено: {d}</div>
        ))}
        {(res.errors ?? []).map((d, i) => (
          <div key={`e${i}`} style={{ ...C.dim, color: C.warn }}>⚠ {d}</div>
        ))}
      </div>
    )}
    </>
  );
}

function UpdatesSection({ st, update }: { st: Status; update: (k: keyof Settings, v: unknown) => Promise<boolean> }) {
  const [info, setInfo] = useState<UpdInfo | null>(null);
  const [busy, setBusy] = useState("");
  const [ver, setVer] = useState<PluginVer | null>(null);
  useEffect(() => {
    pluginVersion().then(setVer).catch(() => setVer(null));
  }, []);
  const test = st.settings.update_channel === "test";
  const check = async () => {
    setBusy("Перевіряю…");
    try {
      setInfo(await checkUpdates());
    } catch (e) {
      toaster.toast({ title: "AutoFPS", body: `Не вдалося перевірити: ${errText(e)}` });
    } finally {
      setBusy("");
    }
  };
  const deckyInstall = async (url: string, name: string, ver: string, sha: string) => {
    setBusy(`Decky встановлює ${name}…`);
    try {
      // Decky сам покаже вікно підтвердження, завантажить (перевірить sha256) і встановить
      await deckyBackend().call("utilities/install_plugin", url, name, ver, sha, 2);
    } catch (e) {
      toastErr(e);
    } finally {
      setBusy("");
    }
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
    <PanelSection title={`Оновлення · ${ALL}`}>
      <div style={C.card} data-testid="plugin-version">
        <div style={{ fontSize: "13px", fontWeight: 700 }}>
          AutoFPS {ver ? withBuild(ver.version, ver.build) : "…"}
        </div>
        <div style={C.dim}>{test ? "Отримую тестові збірки з main (можуть бути нестабільні)" : "Отримую лише стабільні релізи"}</div>
      </div>
      <AToggle
        label="Тестові збірки"
        description="Оновлюватися й на проміжні збірки з гілки main: нове раніше, але можливі помилки. Вимкнеш — лише стабільні релізи (зі збірки, новішої за стабільну, назад AutoFPS не відкочує)"
        checked={test}
        disabled={!!busy}
        onChange={async (v) => {
          if (await update("update_channel", v ? "test" : "stable")) {
            setInfo(null);
            setVer((x) => (x ? { ...x, channel: v ? "test" : "stable" } : x));
          }
        }}
      />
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
          {h && row("FSR 4 Lite + OptiScaler", h.installed ? `${h.installed}${h.installed_verified === false ? " (не перевірена)" : ""}` : "не завантажено", h.latest, !!h.update, h.check_error)}
        </div>
      )}
      {a?.update && a.url && (
        <PanelSectionRow>
          <ActionButton
            disabled={!!busy || !a.sha256}
            description={!a.sha256 ? "GitHub не дав контрольну суму — AutoFPS такий реліз не ставить" : a.prerelease ? "Тестова збірка" : undefined}
            onClick={() => deckyInstall(a.url, "AutoFPS", withBuild(a.latest, a.latest_build) ?? a.latest!, a.sha256)}
          >
            Оновити AutoFPS до {withBuild(a.latest, a.latest_build)}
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
            danger={h.verified === false}
            description={
              h.verified === false
                ? `AutoFPS ще не перевірив цю версію${h.verified_version ? ` (перевірена — ${h.verified_version})` : ""}: можливі падіння чи артефакти — оновлюй, лише якщо готовий перевірити сам`
                : undefined
            }
            onClick={async () => {
              setBusy("Завантажую FSR 4 Lite (~300 МБ)…");
              try {
                const r = must(await hlxUpdate());
                toaster.toast({ title: "AutoFPS", body: `FSR 4 Lite ${r.version}: ігри оновляться при наступному запуску` });
              } catch (e) {
                toastErr(e);
              } finally {
                setBusy("");
              }
              check();
            }}
          >
            {busy === "Завантажую FSR 4 Lite (~300 МБ)…" ? busy : `Оновити FSR 4 Lite до ${h.latest}`}
            {h.verified === false ? " (ще не перевірена AutoFPS)" : ""}
          </ActionButton>
        </PanelSectionRow>
      )}
      {info && !a?.update && !m?.update && !h?.update && !info.error && !a?.error && <Note>✓ Усе актуальне</Note>}
      {a && !a.latest && !a.error && <Note>Стабільних релізів AutoFPS на GitHub ще немає{test ? "" : " — увімкни «Тестові збірки», щоб отримувати збірки з main"}</Note>}
    </PanelSection>
  );
}

/** Режим: керування, живлення, тихий режим, енергія, телевізор, звук. */
function ModeTab({ st, update }: { st: Status; update: Upd }) {
  const s = st.settings;
  const ac = !!st.power?.ac;
  const other: keyof Settings = ac ? "bat_mode" : "ac_mode";
  const cur = !s[other] || s[other] === "same" ? s.mode : (s[other] as string);
  // 0.99.5: загальний ліміт FPS (для ігор без свого ліміту) — тут; свій ліміт гри — на вкладці «Гра»
  const key: keyof Settings = ac ? "ac_mode" : "bat_mode";
  const mode = !s[key] || s[key] === "same" ? s.mode : (s[key] as string);
  const [showSlider, setShowSlider] = useState(false);
  const fpsPills = [
    { id: "auto", label: "Авто" },
    { id: "30", label: "30" },
    { id: "40", label: "40" },
    { id: "60", label: "60" },
    ...(st.device.vrr ? [{ id: "vrr", label: "VRR" }] : []),
  ];
  const stable = !!s.stable_mode;
  const power = stable ? "stable" : (s.auto_tdp ?? "off") !== "off" ? "battery" : "full";
  return (
    <>
      <PanelSection title={`Живлення · ${ALL}`}>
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
            ? "Замість VRR — рівний ліміт «Авто» (найвищий FPS, який гра тримає) і найнижче живлення, на якому він тримається. І від батареї, і від зарядки. Менше нагріву, рівні кадри"
            : power === "battery"
              ? "Від батареї — найнижче живлення, на якому гра тримає ліміт FPS. Від зарядки живлення не змінюю. З лімітом VRR — лише з «Економія від батареї у VRR»"
              : "Живлення вибираєш ти або Steam. AutoFPS лише знижує його при перегріві і не дає піднятися вище стелі тихого режиму"}
          {!st.power?.tdp_available ? ". Керування живленням на цьому пристрої недоступне" : ""}
        </Note>
        <Label>Тихий режим</Label>
        <Pills
          small
          options={[
            { id: "off", label: "Вимкнено" },
            { id: "quiet", label: "Тихо" },
            { id: "max_quiet", label: "Максимально тихо" },
          ]}
          value={s.quiet ?? "max_quiet"}
          onPick={(v) => update("quiet", v)}
        />
        <Note>
          {(s.quiet ?? "max_quiet") === "max_quiet"
            ? "Найменша потужність, за якої гра тримає ціль рівно. Спершу знижую графіку (вимогливим іграм — 1440×900), живлення піднімаю, лише коли й мінімальна графіка не тягне. Без турбо (хіба що гра впирається в процесор), APU до 75 °C. З MAKO ціль — 40 FPS гри (80 на екрані)"
            : s.quiet === "quiet"
              ? "Живлення не вище профілю «Продуктивний» без турбо (турбо — лише якщо гра впирається в процесор), графіка — під цю стелю, APU до 80 °C"
              : "Без тихого режиму: живлення — аж до повної потужності, графіку підбираю під неї"}
          {s.quiet !== "off" && !st.power?.tdp_available ? ". Керування живленням недоступне — діє лише графіка" : ""}
          . Вимкнути для окремої гри — вкладка «Гра»
        </Note>
      </PanelSection>
      <PanelSection title={`Керування FPS · ${ALL}`}>
        <AToggle
          label="AutoFPS керує FPS"
          description="AutoFPS ставить ліміт FPS і керує живленням в іграх, де він увімкнений. Підбір графіки працює незалежно від цього перемикача. Його можна змінити на вкладці «Графіка»"
          checked={s.enabled}
          onChange={(v) => update("enabled", v)}
        />
        <Label>Ліміт FPS · {ac ? "від зарядки" : "від батареї"}</Label>
        {stable && mode === "vrr" && <Note>Увімкнено «Стабільно й економно»: замість VRR діє рівний ліміт «Авто» і найнижче живлення, що його тримає</Note>}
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
        <PanelSectionRow>
          <FpsSlider label={ac ? "Ліміт від батареї" : "Ліміт від зарядки"} value={cur} maxHz={st.device.max_hz} vrr={!!st.device.vrr} onCommit={(m) => update(other, m)} />
        </PanelSectionRow>
        <Note>Для ігор без свого ліміту. Свій ліміт окремої гри — вкладка «Гра»</Note>
        <MoreBlock id="main">
          <AToggle
            label="Турбо CPU: авто (експеримент)"
            description="В іграх, що впираються у відеокарту, по черзі грає сесії з турбо й без і лишає краще: вищий FPS або холодніше. Діє, лише коли тихий режим вимкнено і живленням не керує AutoFPS"
            checked={!!s.boost_ab}
            disabled={stable}
            why={stable ? "Не діє в режимі «Стабільно й економно»: турбо там вибирає підбір живлення" : undefined}
            onChange={(v) => update("boost_ab", v)}
          />
          <AToggle
            label="Економія від батареї у VRR"
            description="Від батареї з лімітом VRR знижує живлення, поки FPS тримається з запасом (у 1,3 раза вище цілі). Без цього у VRR живлення не знижується"
            checked={!!s.vrr_eco}
            disabled={stable}
            why={stable ? "Не діє в режимі «Стабільно й економно»: там замість VRR рівний ліміт" : undefined}
            onChange={(v) => update("vrr_eco", v)}
          />
          <AToggle
            label="Вимикати режим Steam Deck в іграх"
            description="Ігри бачать звичайний ПК, а не Steam Deck: усі налаштування графіки, підказки кнопок Xbox, без урізаних пресетів. З наступного запуску гри"
            checked={s.no_deck_mode ?? true}
            onChange={(v) => update("no_deck_mode", v)}
          />
        </MoreBlock>
      </PanelSection>
      <EnergySection st={st} />
      <PanelSection title={`Телевізор · ${ALL}`}>
        <AToggle
          label="Авто для телевізора"
          description="Підключив телевізор — ігри йдуть у 16:9 без смуг, звук іде на телевізор. Відключив — усе назад. Запущену гру треба перезапустити"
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
      <SoundSection />
    </>
  );
}

/** Графіка: вибрана гра й загальні налаштування графіки. */
function GfxTab({ st, update }: { st: Status; update: Upd }) {
  const s = st.settings;
  const sel = useSelected();     // гра з вкладки «Гра» — на неї й діють кнопки розділу «Для цієї гри»
  // уроки падінь і UE5-позначка — саме вибраної гри (перший опит після перемикання може бути про попередню)
  const stFor = sel !== null && (st.selected_appid == null || String(st.selected_appid) === String(sel));
  const offForGame = stFor && ((st.lessons?.items?.length ?? 0) > 0 || (!!st.ue5_crashed && st.settings.ue5_tweak !== false));
  return (
    <>
      <PanelSection title="Для цієї гри">
        <GameLine />
        <GameResolution nativeH={st.device.res?.[1] ?? 0} />
        {stFor && <LessonsNote st={st} />}
        {stFor && <Ue5CrashNote st={st} />}
        {sel !== null && stFor && !offForGame && <Note>Для цієї гри діють загальні налаштування графіки — нічого не вимкнено окремо</Note>}
        {sel !== null && (
          <PanelSectionRow>
            <ActionButton
              description={`${gameTitle(sel)}: підбір графіки почнеться з нуля — від того, що зараз стоїть у меню гри. З наступного запуску`}
              onClick={() =>
                safe(async () => {
                  const r = await retune(String(sel));
                  toaster.toast({ title: "AutoFPS", body: r?.message ?? "Не вдалося" });
                })
              }
            >
              Підібрати графіку заново
            </ActionButton>
          </PanelSectionRow>
        )}
        <PanelSectionRow>
          <ActionButton
            description={`${sel !== null ? gameTitle(sel) : "Вибрана гра"}: графіка, яку змінював AutoFPS, і твіки Unreal / Unity — як до нього. З наступного запуску`}
            onClick={() =>
              safe(async () => {
                const ok = await restoreOriginal(sel !== null ? String(sel) : undefined);
                toaster.toast({ title: "AutoFPS", body: ok ? "Оригінальні налаштування гри повернуться при наступному запуску" : "Цю гру ще не запускали з AutoFPS" });
              })
            }
          >
            Повернути оригінальну графіку гри
          </ActionButton>
        </PanelSectionRow>
      </PanelSection>
      <PanelSection title={`Графіка ігор · ${ALL}`}>
        <AToggle
          label="Підбір графіки"
          description="Не тримає гра ліміт FPS — AutoFPS знижує її графіку, є запас — повертає, але не вище твоїх налаштувань. Змінює з наступного запуску гри. Для ігор, налаштування яких він уміє читати (Unreal, Unity й інші)"
          checked={s.autotune}
          onChange={(v) => update("autotune", v)}
        />
        <AToggle
          label="Чиста картинка"
          description="Ігри на Unreal: без розмиття руху, зерна, хроматичної аберації й віньєтки — чіткіше на маленькому екрані й трохи легше. Ігри з античитом не чіпає. Якщо гра з нею впаде, AutoFPS вимкне її для цієї гри. З наступного запуску гри"
          checked={!!s.clean_picture}
          onChange={(v) => update("clean_picture", v)}
        />
        <Ue5Section st={st} update={update} crash={false} />
        <AToggle
          label="Пропуск заставок"
          description="Без логотипів видавця й рушія на старті: для відомих ігор — перевірений спосіб, для інших на Unreal — загальний. Ігри з античитом не чіпає. Вимкнеш — файли повернуться як було. З наступного запуску гри"
          checked={!!s.skip_intros}
          onChange={(v) => update("skip_intros", v)}
        />
      </PanelSection>
    </>
  );
}

/** Сервіс: оновлення, перевірка й діагностика, Xbox, журнал, прибирання, відновлення й видалення. */
function ServiceTab({ st, update }: { st: Status; update: (k: keyof Settings, v: unknown) => Promise<boolean> }) {
  const sel = useSelected();                            // 0.99.5: самоперевірка — для гри з вкладки «Гра»
  return (
    <>
      <UpdatesSection st={st} update={update} />
      <HealthPanel appid={sel !== null ? String(sel) : st.appid ?? st.tune?.appid ?? null} />
      <PanelSection title="Діагностика">
        <PanelSectionRow>
          <ActionButton
            description="Стан пристрою й журнали AutoFPS — у файл ~/autofps-diagnostics.txt, щоб надіслати разом з описом проблеми"
            onClick={() =>
              safe(async () => {
                const r = must(await collectDiagnostics());
                toaster.toast({ title: "AutoFPS", body: `Збережено ${r.path}` });
              })
            }
          >
            Зібрати діагностику
          </ActionButton>
        </PanelSectionRow>
      </PanelSection>
      <NexusSection />
      {(st.events?.length ?? 0) > 0 && <EventLog events={st.events} />}
      <CleanupSection gameRunning={!!st.appid} />
      <PanelSection title={`Відновлення · ${ALL}`}>
        <RevertAllButton />
      </PanelSection>
      <UninstallSection gameRunning={!!st.appid} />
    </>
  );
}

/** Журнал подій AutoFPS: усе, що плагін зробив, — без спливаючих сповіщень (спливає лише падіння гри). */
function EventLog({ events }: { events: Status["events"] }) {
  const [all, setAll] = useState(false);
  const list = all ? events : events.slice(0, 6);
  return (
    <PanelSection title="Журнал AutoFPS">
      <Note>Що AutoFPS зробив і чому. Спливає лише сповіщення про падіння гри — решта тільки тут</Note>
      {list.map((e, i) => (
        <div
          key={`${e.t}-${i}`}
          style={{
            ...C.dim,
            marginBottom: "4px",
            padding: "6px 8px",
            borderRadius: "8px",
            borderLeft: `3px solid ${e.crash ? C.warn : C.edge}`,
            background: e.crash ? "rgba(255,181,71,0.09)" : "rgba(15,16,32,0.48)",
          }}
        >
          <div style={{ color: C.text, fontSize: "13px", fontWeight: e.crash ? 700 : 600, marginBottom: "2px" }}>
            <span style={{ color: e.crash ? C.warn : C.label.color, fontVariantNumeric: "tabular-nums" }}>{hhmm(e.t)}</span> · {e.title.replace(/^AutoFPS:?\s*/, "")}
          </div>
          <div style={C.dim}>{e.body}</div>
        </div>
      ))}
      {events.length > 6 && (
        <FButton
          onClick={() => setAll(!all)}
          style={{ width: "100%", marginTop: "4px", padding: "6px 0", borderRadius: "10px", fontSize: "12px", background: C.pill }}
        >
          {all ? "Згорнути" : `Показати всі (${events.length})`}
        </FButton>
      )}
    </PanelSection>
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

/** Скільки чекати бекенд, перш ніж сказати «не відповідає» (мс). */
const BACKEND_TIMEOUT = 10000;

function withTimeout<T>(p: Promise<T>, ms: number): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const t = window.setTimeout(() => reject(new Error("бекенд не відповідає")), ms);
    p.then(
      (v) => {
        window.clearTimeout(t);
        resolve(v);
      },
      (e) => {
        window.clearTimeout(t);
        reject(e);
      },
    );
  });
}

/** Відповідь get_status непридатна для меню → текст помилки (інакше ""). */
function statusError(s: unknown): string {
  if (!s || typeof s !== "object") return "бекенд не повернув стан";
  const o = s as Partial<Status>;
  if (o.error) return String(o.error);
  if (!o.settings || typeof o.settings !== "object" || !o.device || typeof o.device !== "object") return "бекенд повернув неповний стан";
  return "";
}

function BackendBanner({ err, down, onRetry }: { err: string; down: boolean; onRetry: () => void }) {
  return (
    <div style={{ ...C.card, borderLeft: `3px solid ${down ? "#ff6b6b" : C.warn}` }} data-testid="backend-banner">
      <div style={{ fontSize: "13px", fontWeight: 700, color: down ? "#ff6b6b" : C.warn }}>
        {down ? "Бекенд AutoFPS не відповідає" : "AutoFPS: помилка бекенда"}
      </div>
      <div style={C.dim}>
        {down
          ? "Перезапусти Decky: ⚙ Decky → Загальне → «Перезапустити Decky» (або перезавантаж консоль). Якщо не допоможе — збери діагностику й опиши проблему на GitHub"
          : "Показую останній відомий стан."}
        {err ? ` Причина: ${err}` : ""}
      </div>
      <ActionButton onClick={onRetry}>Повторити</ActionButton>
    </div>
  );
}

function Content() {
  const [st, setSt] = useState<Status | null>(null);
  const [err, setErr] = useState("");
  const [down, setDown] = useState(false);              // бекенд не відповідає довше за BACKEND_TIMEOUT
  const [retry, setRetry] = useState(0);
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
    let inflight = false;
    let lastOk = Date.now();                             // від відкриття меню / останньої вдалої відповіді
    let again = false;
    const poll = async () => {
      if (inflight) {
        again = true;                                    // вибрали іншу гру посеред запиту — ще раз одразу після
        return;                                          // попередній запит ще висить — не множимо
      }
      inflight = true;
      again = false;
      try {
        followRunning();                                 // запустилась нова гра — вибір один раз переходить на неї
        const want = selectedGame();                     // 0.99.5: стан — для гри з вкладки «Гра», не для запущеної
        const s = await withTimeout(getStatus(want), BACKEND_TIMEOUT);
        if (!alive) return;
        if (want !== selectedGame()) {
          again = true;                                  // відповідь про попередню гру — не показуємо
          return;
        }
        const bad = statusError(s);
        if (bad) {
          setErr(bad);                                   // попередній стан лишається — меню не падає
        } else {
          lastOk = Date.now();
          setErr("");
          setDown(false);
          const j = JSON.stringify(s);
          if (j !== lastJson.current) {
            lastJson.current = j;
            setSt(s);
          }
        }
      } catch (e) {
        if (alive) setErr(errText(e));
      } finally {
        inflight = false;
        if (alive && Date.now() - lastOk >= BACKEND_TIMEOUT) setDown(true);
        if (alive && again) window.setTimeout(poll, 0);
      }
    };
    poll();
    const id = setInterval(poll, 1500);
    const onSel = () => void poll();                      // інша гра — стан для неї одразу, без чекання 1,5 с
    selListeners.add(onSel);
    return () => {
      alive = false;
      clearInterval(id);
      selListeners.delete(onSel);
    };
  }, [visible, retry]);

  useGamepadScroll(rootRef, !!st);
  const again = () => {
    setErr("");
    setDown(false);
    setRetry((n) => n + 1);
  };
  if (!st) {
    return (
      <PanelSection>
        {down ? (
          <BackendBanner err={err} down onRetry={again} />
        ) : err ? (
          <BackendBanner err={err} down={false} onRetry={again} />
        ) : (
          <PanelSectionRow>
            <Field label="Завантаження…" />
          </PanelSectionRow>
        )}
      </PanelSection>
    );
  }
  const update = async (key: keyof Settings, value: unknown): Promise<boolean> => {
    let ok = false;
    try {
      ok = (await setSetting(key, value)) !== false;
    } catch (e) {
      toastErr(e);
      return false;
    }
    if (!ok) {
      toaster.toast({ title: "AutoFPS", body: "Налаштування не збережено — бекенд його не прийняв" });
      return false;
    }
    setSt((cur) => (cur ? { ...cur, settings: { ...cur.settings, [key]: value } as Settings } : cur));
    return true;
  };
  return (
    <div ref={rootRef} className="afps-panel" style={{ paddingBottom: "28px" }}>
      <style>{AFPS_PANEL}</style>
      {(err || down) && (
        <PanelSection>
          <BackendBanner err={err} down={down} onRetry={again} />
        </PanelSection>
      )}
      <PreparedBanner prepared={!!st.uninstall_prepared} />
      <PanelSection>
        <TabBar tab={tab} setTab={setTab} />
      </PanelSection>
      {tab === "game" && <GameTab st={st} update={update} />}
      {tab === "fsr" && <FsrTab st={st} update={update} />}
      {tab === "mako" && <MakoTab st={st} />}
      {tab === "mode" && <ModeTab st={st} update={update} />}
      {tab === "gfx" && <GfxTab st={st} update={update} />}
      {tab === "svc" && <ServiceTab st={st} update={update} />}
    </div>
  );
}

export default definePlugin(() => {
  life.alive = true;
  life.prepared = false;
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
      let ok = true;
      try {
        const recs = Object.values(data?.recs ?? {});
        if (!recs.length) return;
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
        if (ok) await makoCapCleared().catch(() => false);
      } finally {
        capRestored(ok);                       // «Підготувати до видалення» чекає саме на це
      }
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

  // Сон і пробудження: ранній сигнал бекенду (FPS перед сном — не заміри; повтор живлення після)
  const [, sleepOff] = registerSleep(
    SteamClient,
    () => void onSuspendCall().catch(() => false),
    () => void onResumeCall().catch(() => false),
  );

  // Гра запущена без AutoFPS — підказуємо один раз за запуск
  const warned = new Set<number>();
  const makoTried = new Set<number>();
  let seenSince: Record<number, number> = {};
  let lastRunning: number | null = null;
  const watch = window.setInterval(async () => {
    if (!life.alive) return;
    const running = runningAppId();
    followRunning(running);                                  // меню закрите — вибір гри однаково йде за новим запуском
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
  let tvNative: [number, number] | null = null;          // рідна роздільність телевізора — до неї повертаємо
  let tvSet = false;                                     // AutoFPS змінював внутрішню роздільність gamescope
  const applySystemRes = () => {
    if (!tvSize || !mayWrite()) return;
    try {
      SteamClient.System.DisplayManager?.SetGamescopeInternalResolution(tvSize[0], tvSize[1]);
      tvSet = true;
    } catch {
      /* старий Steam без цієї функції */
    }
  };
  /** onDismount: внутрішня роздільність gamescope на телевізорі — знову рідна (не 1080p від AutoFPS). */
  const resetSystemRes = () => {
    if (!tvSet || !tvNative) return;
    tvSet = false;
    try {
      SteamClient.System.DisplayManager?.SetGamescopeInternalResolution(tvNative[0], tvNative[1]);
    } catch {
      /* старий Steam без цієї функції */
    }
  };
  // DOCK_PREV ({appid: [було до ТВ, поставив AutoFPS]}) — спільний з «Підготувати до видалення»
  const dockSync = async () => {
    if (!mayWrite()) return;
    let d: DisplayState;
    try {
      d = await displayState();
    } catch {
      return;
    }
    if (!mayWrite() || !d || typeof d !== "object") return;   // плагін вивантажили / бекенд дав не те
    d = { ...d, games: d.games ?? {}, handheld: d.handheld ?? {} };
    tvSize = d.enabled && d.external && d.render ? d.render : null;
    tvNative = d.external ? [d.external.w, d.external.h] : null;
    applySystemRes();
    const key = d.enabled && d.external ? `${d.external.connector}:${d.external.w}x${d.external.h}` : "";
    if (key === dockKey) return;
    dockKey = key;
    const target = key ? d.games : d.handheld;
    // своя роздільність гравця з властивостей гри в Steam (напр. 1280×800) — не губимо:
    // на ТВ не чіпаємо гри з власним значенням, після ТВ повертаємо те, що стояло до нас
    let prev: Record<string, [string, string]> = {};
    try {
      prev = JSON.parse(localStorage.getItem(DOCK_PREV) || "{}");
    } catch {
      prev = {};
    }
    const getRes = async (id: string): Promise<string | null> => {
      try {
        return String(await Promise.resolve(SteamClient.Apps.GetResolutionOverrideForApp(Number(id))));
      } catch {
        return null;
      }
    };
    let n = 0;
    for (const [id, r0] of Object.entries(target)) {
      if (!mayWrite()) return;                           // onDismount посеред циклу — далі не пишемо
      let r = r0;
      const ours = !!d.handheld[id] && d.handheld[id] !== "Default";   // роздільність, яку веде AutoFPS
      if (key) {
        const was = await getRes(id);
        if (was && was !== "Default" && !ours && !(id in prev)) continue;   // вибір гравця
        if (!(id in prev)) prev[id] = [was ?? "Default", r];
        else prev[id][1] = r;
      } else if (id in prev) {
        const [was, set] = prev[id];
        const cur = await getRes(id);
        delete prev[id];
        if (cur && cur !== set) continue;                 // гравець змінив її сам, поки був ТВ
        if (!ours) r = was;
      } else if (!ours) {
        continue;                                         // не ми ставили на ТВ — не чіпаємо
      }
      try {
        SteamClient.Apps.SetAppResolutionOverride(Number(id), r);
        n++;
      } catch {
        /* гру видалено */
      }
    }
    try {
      localStorage.setItem(DOCK_PREV, JSON.stringify(prev));
    } catch {
      /* сховище недоступне */
    }
    if (!key) await displayRestored().catch(() => false);
    // без спливаючого сповіщення (вимога 20.12: тости — лише про падіння гри)
    void n;
  };
  dockSync();
  const onDisplay = () => {
    dockSync();
  };
  addEventListener("autofps_display", onDisplay);

  // Тихий режим: вимогливі ігри — «Роздільність гри» 1440×900 (діє з наступного запуску)
  let quietBusy = false;
  const quietSync = async () => {
    if (quietBusy || !mayWrite()) return;
    quietBusy = true;
    try {
      const st = await quietResState();
      if (st.tv) return;
      let prev: Record<string, string> = {};
      try {
        prev = JSON.parse(localStorage.getItem(QUIET_PREV) || "{}");
      } catch {
        prev = {};
      }
      const cur: Record<string, string | null> = {};
      for (const id of new Set([...Object.keys(st.want), ...Object.keys(prev)])) {
        try {
          const v = await Promise.resolve(SteamClient.Apps.GetResolutionOverrideForApp(Number(id)));
          cur[id] = v ? String(v) : "Default";
        } catch {
          cur[id] = null;                                   // Steam не відповів — цю гру цього разу пропускаємо
        }
      }
      const plan = planQuietRes(st.want, prev, cur);
      const failed: QuietOp[] = [];
      if (!mayWrite()) return;
      for (const op of plan.ops) {
        try {
          // може повернути проміс — відхилений теж ловимо (гру видалено, Steam відмовив)
          await Promise.resolve(SteamClient.Apps.SetAppResolutionOverride(Number(op.appid), op.res));
        } catch {
          failed.push(op);
        }
      }
      const next = settleQuietRes(plan.next, prev, failed);
      localStorage.setItem(QUIET_PREV, JSON.stringify(next));
      // бекенду: де 1440×900 справді від нас (своя роздільність гравця в Steam — не 900p тихого режиму)
      await quietResApplied(appliedQuietRes(st.want, next));
    } catch {
      /* бекенд недоступний — наступного разу */
    } finally {
      quietBusy = false;
    }
  };
  quietSync();
  const onQuietRes = () => void quietSync();
  addEventListener("autofps_quiet_res", onQuietRes);
  const quietTimer = window.setInterval(() => void quietSync(), 60000);

  return {
    name: "AutoFPS",
    titleView: (
      <div className={staticClasses.Title} style={{ display: "flex", alignItems: "center", gap: "10px", flex: 1, minWidth: 0, paddingTop: 0 }}>
        <img
          src={iconUrl}
          alt=""
          draggable={false}
          style={{ width: "30px", height: "30px", flex: "0 0 auto", borderRadius: "8px", boxShadow: C.glow }}
        />
        <div style={{ flex: 1, fontWeight: 700 }}>AutoFPS</div>
        <FButton
          onClick={() => openTab("mode")}
          style={{ width: "34px", minWidth: "34px", height: "30px", padding: 0, display: "flex", alignItems: "center", justifyContent: "center" }}
        >
          <FaCog size={16} />
        </FButton>
      </div>
    ),
    content: <Content />,
    icon: <LogoButton />,
    onDismount() {
      life.alive = false;                                // незавершені набір MAKO / ТВ / тихий режим більше не пишуть
      resetSystemRes();
      // ліміт справжніх кадрів, який AutoFPS поставив у MAKO, — назад (після перезапуску плагіна
      // бекенд поставить його знову, якщо гра ще йде)
      makoCapPending()
        .then((r) => r && onMakoCapRestore(r))
        .catch(() => undefined);
      removeEventListener("autofps_toast", onToast);
      removeEventListener("autofps_mako_cap", onMakoCap);
      removeEventListener("autofps_mako_cap_restore", onMakoCapRestore);
      window.clearInterval(watch);
      removeEventListener("autofps_display", onDisplay);
      removeEventListener("autofps_quiet_res", onQuietRes);
      window.clearInterval(quietTimer);
      try {
        keyReg?.unregister?.();
      } catch {
        /* уже знято */
      }
      sleepOff();
    },
  };
});
