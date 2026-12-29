import Foundation

struct LifeDatesProblem: Equatable {
    let field: String
    let message: String
}

private let MAX_LIVING_AGE_YEARS = 120

/// The person forms' life-date check before Save: the first problem, in the server's order. The
/// server is the guard (a 422). Dates are `YYYY-MM-DD` compared as strings; "" means not entered.
/// Twins: web/src/lib/lifeDates.ts `lifeDatesProblem` and Android ui/LifeDates.kt (same rules, same
/// messages); server app/services/life_dates.py `life_date_errors`.
func lifeDatesProblem(birthDate: String, birthYear: String, deceased: Bool, deceasedOn: String,
                      deceasedApproximate: Bool, today: String) -> LifeDatesProblem? {
    let year = Int(birthYear)
    let thisYear = Int(today.prefix(4)) ?? 0
    if let year, year > thisYear {
        return LifeDatesProblem(field: "birth_year", message: "Birth year can't be in the future.")
    }
    if birthDate > today {
        return LifeDatesProblem(field: "birth_date", message: "Date of birth can't be in the future.")
    }
    // Only a whole year: "19" on the way to "1990" is not one yet.
    let born = birthDate.isEmpty ? birthYear : String(birthDate.prefix(4))
    if !deceased, born.range(of: "^[1-9][0-9]{3}$", options: .regularExpression) != nil,
       let bornYear = Int(born), bornYear < thisYear - MAX_LIVING_AGE_YEARS {
        return LifeDatesProblem(
            field: birthDate.isEmpty ? "birth_year" : "birth_date",
            message: "This person would be over \(MAX_LIVING_AGE_YEARS) years old. Mark them as deceased or correct when they were born."
        )
    }
    // Only for someone marked deceased: a date left on a person marked alive again never blocks an edit.
    guard deceased, !deceasedOn.isEmpty else { return nil }
    if deceasedOn > today {
        return LifeDatesProblem(field: "deceased_on", message: "Date of passing can't be in the future.")
    }
    // An approximate date of passing is only its year, so it may fall earlier in the birth year.
    let deathYear = Int(deceasedOn.prefix(4)) ?? 0
    let beforeYear = year.map { deathYear < $0 } ?? false
    let beforeDate = !birthDate.isEmpty &&
        (deceasedApproximate ? deathYear < (Int(birthDate.prefix(4)) ?? 0) : deceasedOn < birthDate)
    return beforeYear || beforeDate
        ? LifeDatesProblem(field: "deceased_on", message: "Date of passing can't be before the date of birth.") : nil
}

/// True while the form still holds the life dates `member` was stored with. The server accepts those
/// unchanged, so an impossible date from before it refused them never blocks a rename. Twins: web
/// EditDetailsDialog.tsx `leaveDates`, Android ui/LifeDates.kt `lifeDatesUnchanged`.
func lifeDatesUnchanged(_ member: MemberDto, birthDate: String, birthYear: String, deceased: Bool,
                        deceasedOn: String, deceasedApproximate: Bool) -> Bool {
    birthDate == (member.birth_date ?? "") &&
        birthYear == (member.birth_year.map(String.init) ?? "") &&
        deceased == member.is_deceased &&
        (!deceased || (deceasedOn == (member.deceased_on ?? "") && deceasedApproximate == member.deceased_on_approximate))
}
