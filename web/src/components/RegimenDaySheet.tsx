import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DoseDayCard, type DoseHistoryIntake, type DoseHistoryRegimen } from "@/components/DoseHistory";

/** One recorded day in the offline viewer, which lists every dose and opens the day from its row. */
export function RegimenDaySheet({ onClose, date, personName, supplement, intakes }: {
  onClose: () => void; date: string; personName: string; supplement: DoseHistoryRegimen; intakes: readonly DoseHistoryIntake[];
}) {
  return (
    <Dialog open onOpenChange={v => { if (!v) onClose(); }}>
      <DialogContent hideClose className="break-words [overflow-wrap:anywhere] motion-reduce:data-[state=open]:animate-none" overlayClassName="motion-reduce:data-[state=open]:animate-none">
        <DialogHeader>
          <DialogTitle>Dose history</DialogTitle>
          <DialogDescription>{personName} · {supplement.name}</DialogDescription>
        </DialogHeader>
        <DoseDayCard date={date} today="" personName={personName} supplement={supplement} history={{ state: "known", value: intakes }} canEdit={false} />
        <Button variant="outline" className="min-h-11 h-auto whitespace-normal" onClick={onClose}>Go back</Button>
      </DialogContent>
    </Dialog>
  );
}
