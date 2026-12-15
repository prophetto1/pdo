import enUS from "../../donor/i18n/en-US.json";
import deDECalendar from "../live/i18n/de-DE.calendar.json";
import elGRCalendar from "../live/i18n/el-GR.calendar.json";
import enUSCalendar from "../live/i18n/en-US.calendar.json";
import esESCalendar from "../live/i18n/es-ES.calendar.json";
import frFRCalendar from "../live/i18n/fr-FR.calendar.json";
import hiINCalendar from "../live/i18n/hi-IN.calendar.json";
import idIDCalendar from "../live/i18n/id-ID.calendar.json";
import itITCalendar from "../live/i18n/it-IT.calendar.json";
import jaJPCalendar from "../live/i18n/ja-JP.calendar.json";
import koKRCalendar from "../live/i18n/ko-KR.calendar.json";
import mkMKCalendar from "../live/i18n/mk-MK.calendar.json";
import nlNLCalendar from "../live/i18n/nl-NL.calendar.json";
import ptBRCalendar from "../live/i18n/pt-BR.calendar.json";
import ruRUCalendar from "../live/i18n/ru-RU.calendar.json";
import trTRCalendar from "../live/i18n/tr-TR.calendar.json";
import ukUACalendar from "../live/i18n/uk-UA.calendar.json";
import viVNCalendar from "../live/i18n/vi-VN.calendar.json";
import zhCNCalendar from "../live/i18n/zh-CN.calendar.json";

export const supportedLocales = [
  "de-DE",
  "el-GR",
  "en-US",
  "es-ES",
  "fr-FR",
  "hi-IN",
  "id-ID",
  "it-IT",
  "ja-JP",
  "ko-KR",
  "mk-MK",
  "nl-NL",
  "pt-BR",
  "ru-RU",
  "tr-TR",
  "uk-UA",
  "vi-VN",
  "zh-CN",
] as const;

export type AppLocale = (typeof supportedLocales)[number];

export const defaultLocale: AppLocale = "en-US";

function mergeCalendarProjection(
  base: typeof enUS,
  projection: typeof enUSCalendar,
) {
  return {
    ...base,
    navigation: {
      ...base.navigation,
      keyboardShortcuts: {
        ...base.navigation.keyboardShortcuts,
        items: {
          ...base.navigation.keyboardShortcuts.items,
          ...projection.navigation.keyboardShortcuts.items,
        },
      },
    },
    tasks: {
      ...base.tasks,
      properties: {
        ...base.tasks.properties,
        added: "Added",
        due: "Due",
      },
      detail: {
        ...base.tasks.detail,
        comments: "Comments",
        noComments: "No comments yet",
        history: "History",
        historyCount: "({{count}})",
      },
      calendar: projection.tasks.calendar,
    },
  };
}

export const resources = {
  "de-DE": deDECalendar,
  "el-GR": elGRCalendar,
  "en-US": mergeCalendarProjection(enUS, enUSCalendar),
  "es-ES": esESCalendar,
  "fr-FR": frFRCalendar,
  "hi-IN": hiINCalendar,
  "id-ID": idIDCalendar,
  "it-IT": itITCalendar,
  "ja-JP": jaJPCalendar,
  "ko-KR": koKRCalendar,
  "mk-MK": mkMKCalendar,
  "nl-NL": nlNLCalendar,
  "pt-BR": ptBRCalendar,
  "ru-RU": ruRUCalendar,
  "tr-TR": trTRCalendar,
  "uk-UA": ukUACalendar,
  "vi-VN": viVNCalendar,
  "zh-CN": zhCNCalendar,
} as const;
