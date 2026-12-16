import { type InfiniteData, useMutation, useQueryClient } from "@tanstack/react-query";
import { Pencil } from "lucide-react";
import { type ReactNode, useId, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api } from "@/lib/api";
import { documentName } from "@/lib/documents";
import type { DocumentMeta } from "@/lib/types";

/** One rename form shared by the document row and detail page. */
export function RenameDocumentDialog({ familyId, doc, trigger }: {
  familyId: string;
  doc: DocumentMeta;
  trigger?: ReactNode;
}) {
  const qc = useQueryClient();
  const inputId = useId();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const save = useMutation({
    mutationFn: () => api.updateDocument(familyId, doc.id, { display_name: name }),
    onSuccess: (updated) => {
      qc.setQueryData(["document", familyId, doc.id], updated);
      qc.setQueriesData<DocumentMeta[] | InfiniteData<DocumentMeta[]>>(
        { queryKey: ["documents", familyId] },
        (old) => {
          const rename = (items: DocumentMeta[]) => items.map((item) => item.id === doc.id ? updated : item);
          if (!old) return old;
          return Array.isArray(old) ? rename(old) : { ...old, pages: old.pages.map(rename) };
        },
      );
      void qc.invalidateQueries({ queryKey: ["documents", familyId] });
      void qc.invalidateQueries({ queryKey: ["collection", familyId] });
      void qc.invalidateQueries({ queryKey: ["search", familyId] });
      setOpen(false);
    },
  });
  return (
    <Dialog open={open} onOpenChange={(next) => { if (!save.isPending) setOpen(next); }}>
      <DialogTrigger
        asChild
        onClick={() => {
          setName(documentName(doc));
          save.reset();
        }}
      >
        {trigger ?? (
          <Button variant="ghost" size="icon" title="Rename" aria-label={`Rename ${documentName(doc)}`}>
            <Pencil />
          </Button>
        )}
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Rename document</DialogTitle>
          <DialogDescription>
            Give it a name that helps you find it. The original file stays the same.
          </DialogDescription>
        </DialogHeader>
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim() && !save.isPending) save.mutate();
          }}
        >
          <Field label="Document name" htmlFor={inputId} hint="Up to 400 characters, without slashes or quotes.">
            <Input
              id={inputId}
              value={name}
              maxLength={400}
              disabled={save.isPending}
              onChange={(e) => setName(e.target.value)}
            />
          </Field>
          {save.isError && (
            <p role="alert" className="text-sm text-destructive">Could not save the name. Try again.</p>
          )}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" disabled={save.isPending} onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={!name.trim() || save.isPending}>
              {save.isPending ? "Saving…" : "Save name"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
