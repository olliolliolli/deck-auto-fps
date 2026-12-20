// UE5 твік: загальне налаштування (перемикач) окремо від позначки окремої гри («падала з твіком»)

import { PanelSectionRow } from "@decky/ui";
import { callable, toaster } from "@decky/api";
import { useState } from "react";
import { gameTitle } from "../steamApps";
import type { Settings, Status } from "../types";
import { C } from "./theme";
import { ActionButton, AToggle, Note } from "./widgets";

const ue5EnableGame = callable<[appid: string], { ok: boolean; error?: string }>("ue5_enable_game");

/** Загальний перемикач «UE5 твік» (settings.ue5_tweak) і під ним — позначка гри, що падала.
 *  crash=false — позначку гри показує розділ «Для цієї гри» (вкладка «Графіка», 0.99.5). */
export function Ue5Section({ st, update, crash = true }: { st: Status; update: (k: keyof Settings, v: unknown) => Promise<unknown>; crash?: boolean }) {
  return (
    <>
      <AToggle
        label="UE5 твік"
        description="Ігри на Unreal Engine 5: менше підвисань (кеш шейдерів), рівніший кадр, дешевші важкі ефекти. Якщо гра з ним впаде, AutoFPS вимкне твік для цієї гри. З наступного запуску гри"
        checked={st.settings.ue5_tweak !== false}
        onChange={(v) => update("ue5_tweak", v)}
      />
      {crash && <Ue5CrashNote st={st} />}
    </>
  );
}

/** UE5 твік вимкнено для гри, що з ним падала: пояснення й кнопка «увімкнути лише для неї». */
export function Ue5CrashNote({ st }: { st: Status }) {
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
          description="Твік повернеться з наступного запуску цієї гри. Якщо вона знову впаде — AutoFPS знову його вимкне"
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
