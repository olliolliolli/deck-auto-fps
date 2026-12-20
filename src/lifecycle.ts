// Стан плагіна в цьому сеансі Steam: після onDismount фонові задачі (набір MAKO, телевізор,
// тихий режим) більше нічого не пишуть у Steam / MAKO; після «Підготувати до видалення» — теж.

export const life = {
  /** false — плагін вимкнено / вивантажено (onDismount) */
  alive: true,
  /** true — гравець натиснув «Підготувати до видалення»: роздільності ігор більше не ставимо */
  prepared: false,
};

/** Можна писати в Steam / MAKO від імені AutoFPS. */
export const mayWrite = () => life.alive && !life.prepared;
