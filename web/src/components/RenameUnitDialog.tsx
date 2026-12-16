import { useMutation } from "@tanstack/react-query";
import { Pencil } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError } from "@/lib/api";
import type { Unit } from "@/lib/types";
import { useAuth } from "@/providers/AuthProvider";

export function RenameUnitDialog({ unit }: { unit: Unit }) {
  const { refreshUser } = useAuth();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(unit.name);

  const mutation = useMutation({
    mutationFn: () => api.renameUnit(unit.id, name.trim()),
    onSuccess: async () => {
      await refreshUser();
      toast.success("Unit renamed");
      setOpen(false);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not rename."),
  });

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        if (o) setName(unit.name);
      }}
    >
      <DialogTrigger asChild>
        <Button variant="ghost" size="icon" className="size-8" aria-label={`Rename ${unit.name}`}>
          <Pencil />
        </Button>
      </DialogTrigger>
      <DialogContent>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            mutation.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>Rename unit</DialogTitle>
            <DialogDescription>Give this unit a clearer name.</DialogDescription>
          </DialogHeader>
          <div className="mt-4 space-y-4">
            <Field label="Unit name" htmlFor="rename-unit">
              <Input
                id="rename-unit"
                required
                autoFocus
                maxLength={200}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </Field>
            <Button type="submit" className="w-full" disabled={mutation.isPending || !name.trim()}>
              {mutation.isPending && <Spinner className="size-4 text-primary-foreground" />}
              Save
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
