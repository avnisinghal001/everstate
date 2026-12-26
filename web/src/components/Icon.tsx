import type { ComponentProps } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import type { IconSvgElement } from "@hugeicons/react";
import {
  Activity01Icon,
  Add01Icon,
  Alert02Icon,
  ArrowRight01Icon,
  ArrowUp01Icon,
  Brain01Icon,
  Cancel01Icon,
  CheckListIcon,
  CheckmarkCircle02Icon,
  ChevronDownIcon,
  ChevronRightIcon,
  CodeIcon,
  Copy01Icon,
  Database01Icon,
  Delete02Icon,
  File01Icon,
  FileExportIcon,
  FileImportIcon,
  GridViewIcon,
  InformationCircleIcon,
  Key01Icon,
  Loading03Icon,
  Logout03Icon,
  Menu01Icon,
  Message01Icon,
  MessageMultiple01Icon,
  Moon02Icon,
  PencilEdit01Icon,
  RefreshIcon,
  Search01Icon,
  ServerStack01Icon,
  SparklesIcon,
  Sun03Icon,
  Tag01Icon,
  Tick02Icon,
  Upload01Icon,
  User03Icon,
  UserGroupIcon,
  UserIdVerificationIcon,
} from "@hugeicons/core-free-icons";

export const icons = {
  activity: Activity01Icon,
  add: Add01Icon,
  alert: Alert02Icon,
  arrowRight: ArrowRight01Icon,
  arrowUp: ArrowUp01Icon,
  brain: Brain01Icon,
  cancel: Cancel01Icon,
  checklist: CheckListIcon,
  checkCircle: CheckmarkCircle02Icon,
  chevronDown: ChevronDownIcon,
  chevronRight: ChevronRightIcon,
  code: CodeIcon,
  copy: Copy01Icon,
  database: Database01Icon,
  delete: Delete02Icon,
  file: File01Icon,
  fileExport: FileExportIcon,
  fileImport: FileImportIcon,
  grid: GridViewIcon,
  info: InformationCircleIcon,
  key: Key01Icon,
  loading: Loading03Icon,
  logout: Logout03Icon,
  menu: Menu01Icon,
  message: Message01Icon,
  messages: MessageMultiple01Icon,
  moon: Moon02Icon,
  pencil: PencilEdit01Icon,
  refresh: RefreshIcon,
  search: Search01Icon,
  server: ServerStack01Icon,
  sparkles: SparklesIcon,
  sun: Sun03Icon,
  tag: Tag01Icon,
  team: UserGroupIcon,
  tick: Tick02Icon,
  upload: Upload01Icon,
  user: User03Icon,
  users: UserGroupIcon,
  userCheck: UserIdVerificationIcon,
} satisfies Record<string, IconSvgElement>;

export type IconName = keyof typeof icons;

export interface IconProps extends Omit<ComponentProps<typeof HugeiconsIcon>, "icon"> {
  name: IconName;
  icon?: IconSvgElement;
}

export function Icon({ name, size = 18, strokeWidth = 1.6, ...rest }: IconProps) {
  return <HugeiconsIcon icon={icons[name]} size={size} strokeWidth={strokeWidth} aria-hidden="true" {...rest} />;
}
