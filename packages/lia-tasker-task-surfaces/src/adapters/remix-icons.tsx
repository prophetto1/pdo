/**
 * Donor icon adapter: Remix Icon only.
 *
 * Donor code (packages/lia-tasker-task-surfaces/donor/**) was written against
 * lucide-react. This repo permits exactly one icon brand — `@remixicon/react`
 * (governance/gen2-gates/05-frontend-and-design.md § Icons). Rather than diverge
 * from donor upstream at every call site, donor modules import icon components
 * from `@tasker/icons`, which the package vite plugin resolves to this file.
 *
 * Every export below is a Remix icon. Lucide-shaped props (`strokeWidth`,
 * `absoluteStrokeWidth`) are accepted and dropped so donor call sites keep
 * compiling; Remix sizes via `size` and colours via `color`/`className`.
 *
 * Replaces the previous `phosphor-icons.tsx` adapter, which satisfied the
 * lucide call sites but used another prohibited brand.
 */

import * as Remix from "@remixicon/react";
import {
  type ComponentPropsWithoutRef,
  type ComponentType,
  forwardRef,
} from "react";

type CompatIconProps = ComponentPropsWithoutRef<"svg"> & {
  absoluteStrokeWidth?: boolean;
  size?: number | string;
  strokeWidth?: number | string;
  weight?: unknown;
};

const iconSet = Remix as unknown as Record<
  string,
  ComponentType<Record<string, unknown>>
>;

function remixIcon(name: string) {
  // Fallback keeps a missing mapping visible without crashing the surface.
  const Icon = iconSet[name] ?? iconSet.RiQuestionLine;
  const CompatIcon = forwardRef<SVGSVGElement, CompatIconProps>(
    (
      {
        absoluteStrokeWidth: _absoluteStrokeWidth,
        strokeWidth: _strokeWidth,
        weight: _weight,
        ...props
      },
      ref,
    ) => <Icon {...props} ref={ref} />,
  );
  CompatIcon.displayName = `TaskerRemix(${name})`;
  return CompatIcon;
}

export const Archive = remixIcon("RiArchiveLine");
export const ArrowDownAZ = remixIcon("RiSortAsc");
export const ArrowDownToLine = remixIcon("RiDownloadLine");
export const ArrowRight = remixIcon("RiArrowRightLine");
export const ArrowRightLeft = remixIcon("RiArrowLeftRightLine");
export const ArrowUp = remixIcon("RiArrowUpLine");
export const ArrowUpAZ = remixIcon("RiSortDesc");
export const ArrowUpRight = remixIcon("RiArrowRightUpLine");
export const ArrowUpToLine = remixIcon("RiUploadLine");
export const Bell = remixIcon("RiNotification3Line");
export const BetweenHorizontalEnd = remixIcon("RiAlignBottom");
export const BetweenHorizontalStart = remixIcon("RiAlignTop");
export const BetweenVerticalEnd = remixIcon("RiAlignRight");
export const BetweenVerticalStart = remixIcon("RiAlignLeft");
export const Bold = remixIcon("RiBold");
export const Bookmark = remixIcon("RiBookmarkLine");
export const BookOpen = remixIcon("RiBookOpenLine");
export const Box = remixIcon("RiBox3Line");
export const Boxes = remixIcon("RiStackLine");
export const Braces = remixIcon("RiBracesLine");
export const Briefcase = remixIcon("RiBriefcaseLine");
export const Building2 = remixIcon("RiBuilding2Line");
export const Calendar = remixIcon("RiCalendarLine");
export const CalendarClock = remixIcon("RiCalendarScheduleLine");
export const CalendarDays = remixIcon("RiCalendar2Line");
export const CalendarIcon = remixIcon("RiCalendarLine");
export const CalendarX = remixIcon("RiCalendarCloseLine");
export const Check = remixIcon("RiCheckLine");
export const CheckIcon = remixIcon("RiCheckLine");
export const ChevronDown = remixIcon("RiArrowDownSLine");
export const ChevronDownIcon = remixIcon("RiArrowDownSLine");
export const ChevronLeft = remixIcon("RiArrowLeftSLine");
export const ChevronLeftIcon = remixIcon("RiArrowLeftSLine");
export const ChevronRight = remixIcon("RiArrowRightSLine");
export const ChevronRightIcon = remixIcon("RiArrowRightSLine");
export const ChevronsUp = remixIcon("RiArrowUpDoubleLine");
export const ChevronsUpDown = remixIcon("RiExpandUpDownLine");
export const ChevronsUpDownIcon = remixIcon("RiExpandUpDownLine");
export const ChevronUp = remixIcon("RiArrowUpSLine");
export const ChevronUpIcon = remixIcon("RiArrowUpSLine");
export const Circle = remixIcon("RiCheckboxBlankCircleLine");
export const CircleAlert = remixIcon("RiErrorWarningLine");
export const CircleAlertIcon = remixIcon("RiErrorWarningLine");
export const CircleArrowRight = remixIcon("RiArrowRightCircleLine");
export const CircleCheck = remixIcon("RiCheckboxCircleLine");
export const CircleCheckIcon = remixIcon("RiCheckboxCircleLine");
export const CircleChevronRight = remixIcon("RiArrowRightCircleLine");
export const CircleDashed = remixIcon("RiCheckboxBlankCircleLine");
export const CircleIcon = remixIcon("RiCheckboxBlankCircleLine");
export const CircuitBoard = remixIcon("RiCpuLine");
export const Clock = remixIcon("RiTimeLine");
export const Code = remixIcon("RiCodeLine");
export const Cog = remixIcon("RiSettings3Line");
export const Columns3 = remixIcon("RiLayoutColumnLine");
export const Copy = remixIcon("RiFileCopyLine");
export const Database = remixIcon("RiDatabase2Line");
export const ExternalLink = remixIcon("RiExternalLinkLine");
export const FileText = remixIcon("RiFileTextLine");
export const Filter = remixIcon("RiFilterLine");
export const Flag = remixIcon("RiFlagLine");
export const FlaskConical = remixIcon("RiFlaskLine");
export const Folder = remixIcon("RiFolderLine");
export const FolderGit = remixIcon("RiFolderLine");
export const FolderKanban = remixIcon("RiKanbanView2");
export const Forward = remixIcon("RiCornerUpRightLine");
export const GitBranch = remixIcon("RiGitBranchLine");
export const Github = remixIcon("RiGithubLine");
export const GitMerge = remixIcon("RiGitMergeLine");
export const GitPullRequest = remixIcon("RiGitPullRequestLine");
export const Globe = remixIcon("RiGlobalLine");
export const Grid2x2X = remixIcon("RiGridLine");
export const Hash = remixIcon("RiHashtag");
export const Heading2 = remixIcon("RiH2");
export const Heart = remixIcon("RiHeartLine");
export const History = remixIcon("RiHistoryLine");
export const Home = remixIcon("RiHomeLine");
export const Image = remixIcon("RiImageLine");
export const InfoIcon = remixIcon("RiInformationLine");
export const Italic = remixIcon("RiItalic");
export const Layers = remixIcon("RiStackLine");
export const Layout = remixIcon("RiLayoutLine");
export const Lightbulb = remixIcon("RiLightbulbLine");
export const Link2 = remixIcon("RiLinkM");
export const List = remixIcon("RiListUnordered");
export const ListOrdered = remixIcon("RiListOrdered");
export const ListTodo = remixIcon("RiListCheck3");
export const Loader2Icon = remixIcon("RiLoader4Line");
export const LoaderCircleIcon = remixIcon("RiLoader4Line");
export const LogOut = remixIcon("RiLogoutBoxLine");
export const Maximize2 = remixIcon("RiFullscreenLine");
export const Menu = remixIcon("RiMenuLine");
export const MessageSquare = remixIcon("RiChat1Line");
export const Minus = remixIcon("RiSubtractLine");
export const MoonIcon = remixIcon("RiMoonLine");
export const MoreHorizontal = remixIcon("RiMoreLine");
export const Music = remixIcon("RiMusic2Line");
export const Package = remixIcon("RiBox1Line");
export const Palette = remixIcon("RiPaletteLine");
export const PanelLeftIcon = remixIcon("RiSideBarLine");
export const PanelsTopLeft = remixIcon("RiLayoutLine");
export const Paperclip = remixIcon("RiAttachmentLine");
export const Pencil = remixIcon("RiPencilLine");
export const PenTool = remixIcon("RiQuillPenLine");
export const Phone = remixIcon("RiPhoneLine");
export const PieChart = remixIcon("RiPieChartLine");
export const Plus = remixIcon("RiAddLine");
export const Puzzle = remixIcon("RiPuzzleLine");
export const Quote = remixIcon("RiDoubleQuotesL");
export const Radio = remixIcon("RiRadioLine");
export const Rocket = remixIcon("RiRocketLine");
export const Rows3 = remixIcon("RiLayoutRowLine");
export const ScrollText = remixIcon("RiFileList2Line");
export const Search = remixIcon("RiSearchLine");
export const SearchIcon = remixIcon("RiSearchLine");
export const Settings = remixIcon("RiSettings3Line");
export const Share2 = remixIcon("RiShareLine");
export const Shield = remixIcon("RiShieldLine");
export const ShoppingBag = remixIcon("RiShoppingBagLine");
export const Smile = remixIcon("RiEmotionLine");
export const SquareKanban = remixIcon("RiKanbanView");
export const SquarePlus = remixIcon("RiAddBoxLine");
export const StickyNote = remixIcon("RiStickyNoteLine");
export const SquircleDashed = remixIcon("RiCheckboxBlankLine");
export const Star = remixIcon("RiStarLine");
export const Strikethrough = remixIcon("RiStrikethrough");
export const SunIcon = remixIcon("RiSunLine");
export const Table = remixIcon("RiTableLine");
export const Table2 = remixIcon("RiTableLine");
export const Tag = remixIcon("RiPriceTag3Line");
export const Tags = remixIcon("RiPriceTag3Line");
export const Target = remixIcon("RiFocus3Line");
export const Terminal = remixIcon("RiTerminalLine");
export const ThumbsUp = remixIcon("RiThumbUpLine");
export const Timer = remixIcon("RiTimerLine");
export const Trash2 = remixIcon("RiDeleteBinLine");
export const TriangleAlertIcon = remixIcon("RiAlertLine");
export const Trophy = remixIcon("RiTrophyLine");
export const Tv2 = remixIcon("RiTvLine");
export const Underline = remixIcon("RiUnderline");
export const UnderlineIcon = remixIcon("RiUnderline");
export const User = remixIcon("RiUserLine");
export const UserIcon = remixIcon("RiUserLine");
export const UserRound = remixIcon("RiAccountCircleLine");
export const Users = remixIcon("RiGroupLine");
export const Video = remixIcon("RiVideoLine");
export const Wallet = remixIcon("RiWalletLine");
export const Wand2 = remixIcon("RiMagicLine");
export const Watch = remixIcon("RiTimeLine");
export const X = remixIcon("RiCloseLine");
export const XIcon = remixIcon("RiCloseLine");
export const Zap = remixIcon("RiFlashlightLine");
