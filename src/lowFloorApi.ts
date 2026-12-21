// 1.0.6: виклик бекенду для «дозволити нижче до N» (окремо — щоб компонент LowFloor тестувався без @decky/api)
import { callable } from "@decky/api";

export const setGameLowFloor = callable<[appid: string, floor: number | null], boolean>("set_game_low_floor");
