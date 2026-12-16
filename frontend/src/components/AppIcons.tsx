"use client";
import {
  ArrowLeftRight,
  ArrowUp,
  Bell,
  Blocks,
  Camera,
  Check,
  Columns2,
  Copy,
  ThumbsUp,
  ThumbsDown,
  Eye,
  EyeOff,
  GripVertical,
  LayoutGrid,
  Maximize2,
  MessageSquare,
  MessageSquarePlus,
  Minimize2,
  Moon,
  MoreHorizontal,
  PanelLeft,
  Pencil,
  Pin,
  Plus,
  Settings,
  Sun,
  Trash2,
  X,
} from "lucide-react";

export function ToolAppIcon({ id, size = 18 }: { id: string; size?: number }) {
  if (id === "m365") {
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" style={{ flexShrink: 0 }}>
        <rect x="2" y="2" width="9" height="9" rx="1.5" fill="#F25022" />
        <rect x="13" y="2" width="9" height="9" rx="1.5" fill="#7FBA00" />
        <rect x="2" y="13" width="9" height="9" rx="1.5" fill="#00A4EF" />
        <rect x="13" y="13" width="9" height="9" rx="1.5" fill="#FFB900" />
      </svg>
    );
  }
  if (id === "teams") {
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" style={{ flexShrink: 0 }}>
        <circle cx="17.5" cy="7" r="2.5" fill="#7B83EB" />
        <path d="M16 10.5h4a1.5 1.5 0 0 1 1.5 1.5v4.2a2.8 2.8 0 0 1-5.5 0v-5.7Z" fill="#505AC9" />
        <circle cx="11" cy="6.2" r="2.8" fill="#505AC9" />
        <rect x="2.5" y="9" width="11" height="11" rx="2.4" fill="#4B53BC" />
        <path d="M5.5 12h5v1.5h-1.7v4.5H7.2v-4.5H5.5V12Z" fill="#FFFFFF" />
      </svg>
    );
  }
  if (id === "waypoint") {
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" style={{ flexShrink: 0 }}>
        <rect x="2" y="2" width="20" height="20" rx="5" fill="#0F766E" />
        <path
          d="M12 5.5c-2.9 0-5.2 2.3-5.2 5.1 0 3.7 5.2 8.4 5.2 8.4s5.2-4.7 5.2-8.4c0-2.8-2.3-5.1-5.2-5.1Zm0 7.1a2 2 0 1 1 0-4 2 2 0 0 1 0 4Z"
          fill="#FFFFFF"
        />
      </svg>
    );
  }
  if (id === "github") {
    // Neutral source-control (branch) glyph for the GitHub connector.
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" style={{ flexShrink: 0 }}>
        <rect x="2" y="2" width="20" height="20" rx="5" fill="#24292F" />
        <circle cx="8.5" cy="7" r="1.9" fill="none" stroke="#FFFFFF" strokeWidth="1.6" />
        <circle cx="8.5" cy="17" r="1.9" fill="none" stroke="#FFFFFF" strokeWidth="1.6" />
        <circle cx="15.5" cy="9.5" r="1.9" fill="none" stroke="#FFFFFF" strokeWidth="1.6" />
        <path d="M8.5 8.9v6.2M15.5 11.4c0 2.4-2.2 3.1-5.3 4.2" fill="none" stroke="#FFFFFF" strokeWidth="1.6" strokeLinecap="round" />
      </svg>
    );
  }
  if (id === "gitlab") {
    // Neutral merge-request glyph for the GitLab connector.
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" style={{ flexShrink: 0 }}>
        <rect x="2" y="2" width="20" height="20" rx="5" fill="#C2410C" />
        <circle cx="8" cy="7" r="1.9" fill="none" stroke="#FFFFFF" strokeWidth="1.6" />
        <circle cx="8" cy="17" r="1.9" fill="none" stroke="#FFFFFF" strokeWidth="1.6" />
        <circle cx="16" cy="17" r="1.9" fill="none" stroke="#FFFFFF" strokeWidth="1.6" />
        <path d="M8 8.9v6.2M16 15.1V10a3 3 0 0 0-3-3h-2.2" fill="none" stroke="#FFFFFF" strokeWidth="1.6" strokeLinecap="round" />
      </svg>
    );
  }
  if (id === "ai" || id === "shield") {
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" style={{ flexShrink: 0 }}>
        <rect x="2" y="2" width="20" height="20" rx="5" fill="#D97757" />
        <path
          d="M12 6.2 13.7 10.3 17.8 12 13.7 13.7 12 17.8 10.3 13.7 6.2 12 10.3 10.3 12 6.2Z"
          fill="#FFFFFF"
        />
      </svg>
    );
  }
  return <Blocks size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function CloseIcon({ size = 16 }: { size?: number }) {
  return <X size={size} strokeWidth={2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function PinIcon({ size = 12 }: { size?: number }) {
  return <Pin size={size} strokeWidth={2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function SettingsIcon({ size = 14 }: { size?: number }) {
  return <Settings size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function SunIcon({ size = 14 }: { size?: number }) {
  return <Sun size={size} strokeWidth={2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function MoonIcon({ size = 14 }: { size?: number }) {
  return <Moon size={size} strokeWidth={2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function CopyIcon({ size = 14 }: { size?: number }) {
  return <Copy size={size} strokeWidth={2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function ThumbUpIcon({ size = 14 }: { size?: number }) {
  return <ThumbsUp size={size} strokeWidth={2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function ThumbDownIcon({ size = 14 }: { size?: number }) {
  return <ThumbsDown size={size} strokeWidth={2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function CheckIcon({ size = 14 }: { size?: number }) {
  return <Check size={size} strokeWidth={2.2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function CameraIcon({ size = 14 }: { size?: number }) {
  return <Camera size={size} strokeWidth={2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function EditIcon({ size = 14 }: { size?: number }) {
  return <Pencil size={size} strokeWidth={2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function TrashIcon({ size = 14 }: { size?: number }) {
  return <Trash2 size={size} strokeWidth={2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function BellIcon({ size = 16 }: { size?: number }) {
  return <Bell size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function SidebarToggleIcon({ size = 16 }: { size?: number }) {
  return <PanelLeft size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function PlusIcon({ size = 15 }: { size?: number }) {
  return <Plus size={size} strokeWidth={2.1} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function ChatIcon({ size = 15 }: { size?: number }) {
  return <MessageSquare size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function ToolsGridIcon({ size = 15 }: { size?: number }) {
  return <LayoutGrid size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function ArrowUpIcon({ size = 16 }: { size?: number }) {
  return <ArrowUp size={size} strokeWidth={2.3} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function SplitColumnsIcon({ size = 14 }: { size?: number }) {
  return <Columns2 size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function EyeIcon({ size = 16 }: { size?: number }) {
  return <Eye size={size} strokeWidth={1.8} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function EyeOffIcon({ size = 16 }: { size?: number }) {
  return <EyeOff size={size} strokeWidth={1.8} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function MoreDotsIcon({ size = 14 }: { size?: number }) {
  return <MoreHorizontal size={size} strokeWidth={2} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function GripIcon({ size = 13 }: { size?: number }) {
  return <GripVertical size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function SwapIcon({ size = 14 }: { size?: number }) {
  return <ArrowLeftRight size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function MaximizeIcon({ size = 14 }: { size?: number }) {
  return <Maximize2 size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function MinimizeIcon({ size = 14 }: { size?: number }) {
  return <Minimize2 size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}

export function SplitChatIcon({ size = 14 }: { size?: number }) {
  return <MessageSquarePlus size={size} strokeWidth={1.9} aria-hidden="true" style={{ flexShrink: 0 }} />;
}
