// Уроки падінь (0.92): що AutoFPS сам вимкнув для гри після падінь, і кнопка «Увімкнути для цієї гри»

import { PanelSectionRow } from "@decky/ui";
import { callable, toaster } from "@decky/api";
import { useState } from "react";
import { gameTitle } from "../steamApps";
import type { Status } from "../types";
import { C } from "./theme";
import { ActionButton, Note } from "./widgets";

const lessonsAllow = callable<[appid: string, v: string], { ok: boolean; error?: string }>("lessons_allow");

const STATE: Record<string, string> = {
  confirmed: "причину підтверджено",
  suspect: "під підозрою — згодом перевірю ще раз",
  bisect: "причина серед кількох змін — повертаю по одній за запуск",
  class: "з цим падали інші ігри на цьому рушії",
};

/** Список уроків вибраної гри; кожен пункт — з кнопкою «Увімкнути для цієї гри» (ризик бере гравець). */
export function LessonsNote({ st }: { st: Status }) {
  const [busy, setBusy] = useState("");
  const [done, setDone] = useState<string[]>([]);
  const ls = st.lessons;
  const items = (ls?.items ?? []).filter((x) => !done.includes(x.var));
  if (!ls || !ls.appid || !items.length) return null;
  const appid = ls.appid;
  return (
    <>
      <Note>
        <span style={{ color: C.warn }}>⚠</span> {gameTitle(Number(appid))}: вимкнено після падінь
      </Note>
      {items.map((x) => (
        <PanelSectionRow key={x.var}>
          <ActionButton
            disabled={!!busy}
            description={`${x.label}: ${x.why}${STATE[x.state] ? ` (${STATE[x.state]})` : ""}. Увімкнеш — діє з наступного запуску; якщо гра знову впаде, AutoFPS знову вимкне`}
            onClick={async () => {
              setBusy(x.var);
              const r = await lessonsAllow(appid, x.var).catch((e) => ({ ok: false, error: String(e) }));
              toaster.toast({ title: "AutoFPS", body: r.ok ? `${x.label} для цієї гри — з наступного запуску` : `Не вдалося: ${r.error}` });
              if (r.ok) setDone((d) => [...d, x.var]);
              setBusy("");
            }}
          >
            {`Увімкнути для цієї гри: ${x.label}`}
          </ActionButton>
        </PanelSectionRow>
      ))}
    </>
  );
}
