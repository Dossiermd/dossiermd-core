import SwiftUI

// Who an entry is for, in every person picker and entry form.
// TWIN: web components/MemberChip.tsx `livingFirst`, MemberSelect.tsx and DeceasedNotice.tsx ↔
// Android ui/PersonOptions.kt.

/// Living people first, otherwise in roster order.
func livingFirst(_ members: [MemberDto]) -> [MemberDto] {
    members.filter { !$0.is_deceased } + members.filter(\.is_deceased)
}

func personLabel(_ member: MemberDto) -> String {
    member.is_deceased ? "\(member.display_name) (deceased)" : member.display_name
}

/// A person picker's options: living people first, the others marked.
func personOptions(_ members: [MemberDto]) -> [(String, String)] {
    livingFirst(members).map { ($0.id, personLabel($0)) }
}

let DECEASED_PAST_ONLY = ". Only continue if you are recording past history."

/// For anything that would remind: the server never reminds about a deceased person.
let DECEASED_NO_REMINDERS = ", so no reminders will be sent."

/// Says that the entry is for someone marked deceased; nothing for anyone else.
struct DeceasedNotice: View {
    let person: MemberDto?
    var advice = DECEASED_PAST_ONLY

    var body: some View {
        if let person, person.is_deceased {
            Text("\(person.display_name) is marked deceased\(advice)")
                .font(.footnote)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(toneTint(.OCHRE), in: RoundedRectangle(cornerRadius: 8))
        }
    }
}
