import type { Meta, StoryObj } from "@storybook/react";
import { Badge } from "./badge";
import { Button } from "./button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "./card";

const meta = {
  title: "UI/Card",
  component: Card,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
} satisfies Meta<typeof Card>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The canonical card composition used across the person page domain cards. */
export const Composed: Story = {
  render: () => (
    <Card className="w-80">
      <CardHeader>
        <div className="flex items-center justify-between">
          <CardTitle>Blood pressure</CardTitle>
          <Badge variant="warning">Elevated</Badge>
        </div>
        <CardDescription>Last reading 2 days ago</CardDescription>
      </CardHeader>
      <CardContent>
        <p className="text-2xl font-semibold">128 / 84</p>
        <p className="text-sm text-muted-foreground">mmHg</p>
      </CardContent>
      <CardFooter className="gap-2">
        <Button size="sm">Log reading</Button>
        <Button size="sm" variant="outline">
          View trend
        </Button>
      </CardFooter>
    </Card>
  ),
};
