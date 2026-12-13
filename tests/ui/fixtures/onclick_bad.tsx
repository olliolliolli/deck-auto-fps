// Контрольний приклад для onclick.test.ts: три помилки й чотири правильні варіанти.
// Не входить у збірку (tsconfig бере лише src/).
import type { MouseEvent } from "react";

const install = (name: string) => name.length;
const retune = async (appid?: string) => appid;
const api = { enable: (appid: number) => appid };
const ok = () => 1;
const onEvent = (e: MouseEvent) => e.type;
const anyHandler: any = () => 0;

export function Bad() {
  return (
    <div>
      <button onClick={install}>1</button>
      <button onClick={retune}>2</button>
      <button onClick={api.enable}>3</button>
    </div>
  );
}

export function Good() {
  return (
    <div>
      <button onClick={ok}>4</button>
      <button onClick={onEvent}>5</button>
      <button onClick={anyHandler}>6</button>
      <button onClick={() => install("filter")}>7</button>
    </div>
  );
}
