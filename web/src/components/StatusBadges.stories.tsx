import type { Meta, StoryObj } from "@storybook/react";
import { Badge } from "./ui/badge";
import { eventStatusBadge } from "@/lib/schedule";
import type { EventStatus } from "@/lib/types";

// The shared source-of-truth for event-outcome badges: eventStatusBadge(status) maps a
// resolved status → { label, variant } (or null when still scheduled), so the schedule
// list, calendar, and detail dialog badge an event identically. This story renders each
// through the canonical <Badge> so a variant/label change is reviewed in one place.
const meta = {
  title: "Shared/Status badges",
  component: Badge,
  tags: ["autodocs"],
} satisfies Meta<typeof Badge>;

export default meta;
type Story = StoryObj<typeof meta>;

const STATUSES: EventStatus[] = ["completed", "cancelled", "missed", "scheduled"];

export const EventOutcomes: Story = {
  render: () => (
    <div className="flex flex-wrap items-center gap-2">
      {STATUSES.map((status) => {
        const badge = eventStatusBadge(status);
        return badge ? (
          <Badge key={status} variant={badge.variant}>
            {badge.label}
          </Badge>
        ) : (
          <span key={status} className="text-sm text-muted-foreground">
            {status} → no badge
          </span>
        );
      })}
    </div>
  ),
};
