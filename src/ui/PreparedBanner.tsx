// 1.0: банер «AutoFPS підготовлено до видалення» вгорі меню (статус uninstall_prepared). Поки прапорець стоїть,
// обгортка лише запускає гру, нічого не змінюючи; «Увімкнути знову» знімає прапорець (uninstall_reenable).

import { PanelSection } from "@decky/ui";
import { callable, toaster } from "@decky/api";
import { useEffect, useState } from "react";
import { life } from "../lifecycle";
import { errText } from "./act";
import { C } from "./theme";
import { ActionButton } from "./widgets";

const uninstallReenable = callable<[], { ok?: boolean } | null>("uninstall_reenable");

export function PreparedBanner({ prepared }: { prepared: boolean }) {
  const [busy, setBusy] = useState(false);
  const [gone, setGone] = useState(false);
  useEffect(() => {
    if (!prepared) setGone(false);                       // статус догнав — наступна підготовка знову покаже банер
  }, [prepared]);
  if (!prepared || gone) return null;
  const reenable = async () => {
    setBusy(true);
    try {
      const r = await uninstallReenable();
      if (r && r.ok === false) throw new Error("прапорець не знято");
      life.prepared = false;                             // фонові задачі знову можуть ставити роздільність
      setGone(true);
      toaster.toast({ title: "AutoFPS", body: "AutoFPS знову працює — з наступного запуску гри" });
    } catch (e) {
      toaster.toast({ title: "AutoFPS", body: `Не вдалося ввімкнути: ${errText(e)}` });
    } finally {
      setBusy(false);
    }
  };
  return (
    <PanelSection>
      <div style={{ ...C.card, borderLeft: `3px solid ${C.warn}` }} data-testid="prepared-banner">
        <div style={{ fontSize: "13px", fontWeight: 700, color: C.warn }}>AutoFPS підготовлено до видалення</div>
        <div style={C.dim}>Він нічого не змінює в іграх — лише запускає їх як є.</div>
        <ActionButton disabled={busy} onClick={reenable}>
          {busy ? "Вмикаю…" : "Увімкнути знову"}
        </ActionButton>
      </div>
    </PanelSection>
  );
}
