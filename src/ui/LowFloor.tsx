// 1.0.6: адаптивна нижча ціль для гри з фіксованим лімітом: «40, дозволити до 35». Гра стійко не тримає ліміт навіть
// після підбору графіки й живлення — AutoFPS переходить на нижчу сходинку і запам'ятовує її, лише коли там рівно.

import { useEffect, useState } from "react";
import { setGameLowFloor } from "../lowFloorApi";
import type { GameLimit } from "../types";
import { Label, Note, Pills } from "./widgets";

export function LowFloor({ appid, own, limit, onSet }: {
  appid: string;
  own: string;
  limit: GameLimit;
  onSet?: (appid: string, floor: number | null) => Promise<boolean>;
}) {
  const [pend, setPend] = useState<string | null>(null);
  useEffect(() => setPend(null), [limit.low_floor, appid, own]);   // бекенд повернув нове значення / інша гра чи ліміт
  const cur = pend ?? (limit.low_floor ? String(limit.low_floor) : "off");
  const opts = [{ id: "off", label: "Ні" }, ...(limit.low_opts || []).map((x) => ({ id: String(x), label: `до ${x}` }))];
  const pick = async (id: string) => {
    setPend(id);
    const ok = await (onSet ?? setGameLowFloor)(appid, id === "off" ? null : Number(id)).catch(() => false);
    if (!ok) setPend(null);
  };
  return (
    <>
      <Label>Якщо {own} FPS недосяжні</Label>
      <Pills small options={opts} value={cur} onPick={pick} />
      <Note>
        {limit.low_base
          ? `Зараз діє ${limit.low_base} FPS: ${own} гра не тримала навіть після підбору графіки й живлення`
          : cur === "off"
            ? "Вимкнено — ліміт не знижується, навіть якщо гра його не тримає"
            : `Дозволено до ${cur}: лише якщо ${own} не тримається після підбору графіки й живлення, і лише там, де кадри рівні`}
      </Note>
    </>
  );
}
