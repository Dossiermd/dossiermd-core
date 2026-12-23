import AVFoundation
import ImageIO
import PhotosUI
import SwiftUI
import UIKit

// Twins: web AddFoodDialog EstimateTab ↔ Android ui/FoodEstimate.kt.
func photoEstimateAvailable(_ policyAllowed: Bool, _ status: FoodEstimateStatusOut?) -> Bool {
    policyAllowed && status?.photo == true
}

// Estimate a meal from a description or a photo — the 4th chip of AddFoodDialog
// (Screens/NutritionDialogs.swift), the still-capture sheet behind its camera button, and the
// plate thumbnail the diary row renders. Twin: the web AddFoodDialog Estimate tab ↔ Android
// `ui/NutritionScreen.kt`. The provenance helpers (isApprox / foodSourceLabel /
// estimatedShareLine) and the nutrient metadata live in UI/Nutrients.swift — never redefined here.
//
// Nothing is written until the user confirms: the review step is a compliance control (the
// stored rows are user-entered data a model pre-filled), so there is deliberately no one-tap
// "save all".

fileprivate extension String {
    /// Kotlin `.trim().ifBlank { null }`.
    var blankToNil: String? {
        let t = trimmed
        return t.isEmpty ? nil : t
    }
}

// --- the client-side image rule -------------------------------------------

/// Longest edge of an uploaded plate photo, in PIXELS. Binding on every client: the server
/// accepts png/jpeg/webp only and adds no HEIF decoder, so a default iPhone's HEIC has to be
/// transcoded here — and a ≤1024px JPEG is far under `LARGE_TRANSFER_BYTES`, which is why the
/// upload never needs the large-transfer confirm.
let MEAL_PHOTO_MAX_EDGE: CGFloat = 1024

/// Downscale to [MEAL_PHOTO_MAX_EDGE] on the longest edge and re-encode JPEG at 0.85 — the
/// twin of Android's decode + `Bitmap.CompressFormat.JPEG` and web's canvas re-encode.
func transcodeMealPhoto(_ bytes: Data) -> Data? {
    guard let image = UIImage(data: bytes) else { return nil }
    // UIImage(data:) has scale 1, so `size` is already in pixels.
    let longest = max(image.size.width, image.size.height)
    let factor = longest > MEAL_PHOTO_MAX_EDGE ? MEAL_PHOTO_MAX_EDGE / longest : 1
    let target = CGSize(
        width: max((image.size.width * factor).rounded(), 1),
        height: max((image.size.height * factor).rounded(), 1)
    )
    let format = UIGraphicsImageRendererFormat.default()
    format.scale = 1
    format.opaque = true
    let resized = UIGraphicsImageRenderer(size: target, format: format).image { _ in
        image.draw(in: CGRect(origin: .zero, size: target))
    }
    return resized.jpegData(compressionQuality: 0.85)
}

// --- the estimate tab -------------------------------------------------------

/// One proposed row, held as strings while it is edited.
private struct EstimateDraft: Identifiable {
    let id = UUID()
    var name: String
    var quantity: String
    var serving_unit: String
    /// The full profile the server resolved — the four macro fields are its editable face, so
    /// a catalog-matched row keeps its micronutrients through an edit.
    var nutrients: Nutrients
    var calories: String
    var protein: String
    var carbs: String
    var fat: String
    var source: String
    var confidence: Double?
    var raw_text: String
    /// The server resolved nothing for this fragment: nothing is pre-filled, and the confirm
    /// button stays disabled until the user says what it was (or removes the row).
    var unresolved: Bool

    init(_ item: EstimatedItemOut) {
        let n = item.nutrients ?? Nutrients()
        self.name = item.name
        self.quantity = formatDecimalInput(item.quantity)
        self.serving_unit = item.serving_unit
        self.nutrients = n
        self.calories = item.nutrients == nil ? "" : formatDecimalInput(n.calories)
        self.protein = item.nutrients == nil ? "" : formatDecimalInput(n.protein_g)
        self.carbs = item.nutrients == nil ? "" : formatDecimalInput(n.carbs_g)
        self.fat = item.nutrients == nil ? "" : formatDecimalInput(n.fat_g)
        self.source = item.source
        self.confidence = item.confidence
        self.raw_text = item.raw_text
        self.unresolved = item.nutrients == nil
    }
    /// A row of a retained batch (its person shown again): exactly what was sent.
    init(sent item: FoodEntryItem) {
        self.name = item.name
        self.quantity = formatDecimalInput(item.quantity)
        self.serving_unit = item.serving_unit
        self.nutrients = item.nutrients
        self.calories = formatDecimalInput(item.nutrients.calories)
        self.protein = formatDecimalInput(item.nutrients.protein_g)
        self.carbs = formatDecimalInput(item.nutrients.carbs_g)
        self.fat = formatDecimalInput(item.nutrients.fat_g)
        self.source = item.source
        self.confidence = item.confidence
        self.raw_text = ""
        self.unresolved = false
    }
    // Android EstimateRow.toItem; preserve the hidden profile, parse only the editable face.
    func toItem() -> FoodEntryItem? {
        guard let amount = quantity.isBlank ? 1.0 : parseNumber(quantity),
            let kcal = calories.isBlank ? 0.0 : parseNumber(calories),
            let p = protein.isBlank ? 0.0 : parseNumber(protein),
            let c = carbs.isBlank ? 0.0 : parseNumber(carbs),
            let f = fat.isBlank ? 0.0 : parseNumber(fat) else { return nil }
        var n = nutrients
        n.calories = kcal; n.protein_g = p; n.carbs_g = c; n.fat_g = f
        return FoodEntryItem(name: name.trimmed, quantity: amount,
            serving_unit: serving_unit.isBlank ? "serving" : serving_unit.trimmed,
            nutrients: n, source: source, confidence: confidence)
    }

}

/// Describe the meal (always available) or photograph the plate (only where the deployment has
/// a vision model), get PROPOSED rows back, edit them, and confirm. Hosted by AddFoodDialog's
/// "Estimate" chip; it carries its own confirm action, so that dialog's toolbar Save stays
/// hidden for this tab.
/// The frozen non-file fields of one meal-photo upload attempt.
/// TWIN: Android ui/FoodEstimate.kt MealPhotoFields.
struct MealPhotoFields: Codable, Equatable, Sendable {
    var member_id: String
    var logged_on: String
    var meal: String
}

struct FoodEstimatePanel: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let day: String
    let meal: String
    let photoEnabled: Bool
    /// The probe, for the host the consent dialog has to name. Nil while unresolved — which
    /// never blocks the description box.
    let status: FoodEstimateStatusOut?
    @Binding var submit: CreateSubmit
    @Binding var retryAction: (() -> Void)?
    var showRecovery = true
    #if DEBUG
    /// Test seam (debug builds only): a plate photo (JPEG) staged as if picked. The rendered retry
    /// registry uses it: the system photo picker cannot be driven from a test.
    var seedPhoto: Data? = nil
    #endif
    let onLogged: (FoodEntryBatch) -> Void
    @State private var descriptionText = ""
    @State private var drafts: [EstimateDraft] = []
    /// True once the estimator has answered — the panel switches from compose to confirm.
    @State private var proposed = false
    @State private var aiDisclosure = ""
    /// The transcoded JPEG, uploaded when Estimate runs (so backing out costs no round trip).
    @State private var pendingPhoto: Data? = nil
    @State private var preview: UIImage? = nil
    @State private var mealPhotoId: String? = nil
    /// Set once the batch saves, so the now-referenced plate is NOT deleted on the way out.
    @State private var saved = false
    @State private var busy = false
    @State private var error: String? = nil
    @State private var consentOpen = false
    @State private var capturing = false
    @State private var pickedItem: PhotosPickerItem? = nil
    // The plate photo is its own keyed attempt, separate from the batch's key. Its
    // bytes freeze on Estimate; a lost answer keeps them with Retry of the same upload and key.
    // TWIN: Android ui/FoodEstimate.kt `photoWrite` / web AddFoodDialog EstimateTab `upload`.
    @State private var photoSubmit = CreateSubmit()

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if proposed {
                confirmCard.disabled(submit.editsLocked)
            } else {
                composeCard.disabled(submit.editsLocked || photoSubmit.editsLocked)
            }
            if let error {
                Text(error)
                    .font(.footnote)
                    .foregroundStyle(Color.brandDestructive)
            }
            FormActionMessage(error: photoSubmit.error,
                onRetry: photoSubmit.canReplay ? { if let snapshot = photoSubmit.snapshot { uploadPhoto(snapshot) } } : nil,
                retryEnabled: photoSubmit.canReplay, failureRevision: photoSubmit.failureRevision,
                onStartNewAfterReview: photoSubmit.phase == .PARKED ? { photoSubmit.startNewAfterReview() } : nil)
            if showRecovery {
                FormActionMessage(error: submit.error, onRetry: submit.canRetry ? retryAction : nil,
                    retryEnabled: submit.canRetry, failureRevision: submit.failureRevision,
                    onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
            }
            MedicalDisclaimer(
                "Estimated numbers are a rough guide, not a measurement. " + MEDICAL_DISCLAIMER_TEXT
            )
        }
        #if DEBUG
        .onAppear { if let seedPhoto, pendingPhoto == nil, mealPhotoId == nil { applyPhoto(seedPhoto) } }
        #endif
        .onChange(of: pickedItem) { _, item in
            guard let item else { return }
            Task {
                let bytes = try? await item.loadTransferable(type: Data.self)
                applyPhoto(bytes.flatMap(transcodeMealPhoto))
                pickedItem = nil
            }
        }
        // The host binds the attempt in CreateSubmitStore: a person switch hides it and the shown
        // person's own batch, if any, reseeds the confirm card; else the panel starts afresh.
        .retainsCreateSubmit(owner: owner, onShow: { restored in
            if let restored, reseed(from: restored) { return }
            retryAction = nil; reset()
        }, onAppearRestored: { _ = reseed(from: $0) })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in retryAction = nil; reset() }
        .sheet(isPresented: $capturing) {
            MealPhotoCaptureDialog(
                onCaptured: { bytes in
                    capturing = false
                    applyPhoto(transcodeMealPhoto(bytes))
                },
                onDismiss: { capturing = false }
            )
        }
        .alert("Send this photo to \(providerHost)?", isPresented: $consentOpen) {
            Button("Send and estimate") { grantConsentAndRetry() }
            Button("Cancel", role: .cancel) { consentOpen = false }
        } message: {
            Text(
                "The plate photo — and nothing else from your record — is sent to \(providerHost) "
                    + "to be read. You can withdraw this in Settings at any time."
            )
        }
    }

    /// The external model host, named in the consent dialog so the ask is specific.
    private var providerHost: String { status?.provider_host ?? "the model provider" }

    // --- compose ---

    @ViewBuilder private var composeCard: some View {
        MultilineField("Describe your meal", text: $descriptionText)
        MutedText("Plain words are enough — \"2 eggs, wholemeal toast and a flat white\".")
        if photoEnabled {
            HStack(spacing: 8) {
                Button { capturing = true } label: {
                    Text("Take a photo").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(busy)
                PhotosPicker(selection: $pickedItem, matching: .images) {
                    Text("Choose a photo").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(busy)
                .accessibilityLabel("Choose a plate photo from your library")
            }
        }
        if let preview {
            Image(uiImage: preview)
                .resizable()
                .scaledToFit()
                .frame(maxHeight: 180)
                .clipShape(RoundedRectangle(cornerRadius: 12))
                .accessibilityLabel("The plate photo you're about to send")
            Button("Remove photo") { clearPhoto() }
                .buttonStyle(.borderless)
                .disabled(busy)
        }
        Button { estimate() } label: {
            HStack(spacing: 8) {
                if busy || photoSubmit.saving { ProgressView().controlSize(.small) }
                Text(busy || photoSubmit.saving ? "Estimating…" : "Estimate")
            }
            .frame(maxWidth: .infinity)
        }
        .buttonStyle(.borderedProminent)
        .disabled(busy || (descriptionText.isBlank && pendingPhoto == nil))
    }

    // --- confirm ---

    @ViewBuilder private var confirmCard: some View {
        Text("Check these before saving")
            .font(.headline)
            .fontWeight(.semibold)
        MutedText("Edit anything that's wrong and remove what you didn't eat — nothing is saved until you do.")
        if !aiDisclosure.isEmpty { MutedText(aiDisclosure) }
        if drafts.isEmpty {
            MutedText("We couldn't make anything of that. Try describing it differently.")
        }
        ForEach(drafts.indices, id: \.self) { i in
            EstimateRowEditor(
                draft: $drafts[i],
                hasPhoto: mealPhotoId != nil,
                onRemove: { if drafts.indices.contains(i) { drafts.remove(at: i) } }
            )
        }
        Button { confirm() } label: {
            HStack(spacing: 8) {
                if busy { ProgressView().controlSize(.small) }
                Text(drafts.count == 1 ? "Save 1 item" : "Save \(drafts.count) items")
            }
            .frame(maxWidth: .infinity)
        }
        .buttonStyle(.borderedProminent)
        .disabled(busy || !confirmValid)
        Button("Start over") { reset() }
            .buttonStyle(.borderless)
            .disabled(busy)
    }

    /// Every row needs a name and a calorie figure — which is what forces an unresolved
    /// fragment to be fixed or removed rather than saved as a silent zero.
    private var confirmValid: Bool {
        !drafts.isEmpty && drafts.allSatisfy { !$0.name.isBlank && !$0.calories.isBlank && $0.toItem() != nil }
    }

    // --- actions ---

    /// Estimate: a plate photo not yet stored is first uploaded as its own frozen keyed attempt
    /// (``uploadPhoto(_:)``), which continues to the estimate once the server confirms it.
    private func estimate() {
        guard !busy, !photoSubmit.editsLocked else { return }
        if mealPhotoId == nil, let bytes = pendingPhoto {
            let fields = MealPhotoFields(member_id: memberId, logged_on: day, meal: meal)
            guard let body = try? JSONEncoder().encode(fields) else { return }
            uploadPhoto(WriteSnapshot(owner: formWriteOwner(repo, familyId, memberId, "meal-photos"),
                bodyJson: String(decoding: body, as: UTF8.self),
                key: photoSubmit.snapshot?.key ?? photoSubmit.key,
                capturedAtEpochMs: photoSubmit.snapshot?.capturedAtEpochMs ?? RetryClock.system.wallMs(),
                upload: WriteUpload(parts: [WriteUploadPart(fieldName: "file", filename: "meal.jpg", contentType: "image/jpeg", bytes: bytes)])))
            return
        }
        requestEstimate()
    }

    /// Sends (or resends) the frozen photo attempt. A retry is the same snapshot: same bytes, key.
    private func uploadPhoto(_ proposal: WriteSnapshot) {
        guard formWriteCurrent(proposal, repo: repo), let frozen = photoSubmit.begin(snapshot: proposal) else { return }
        let attempt = photoSubmit.attempt
        error = nil
        Task {
            let result = await runFormWrite(snapshot: frozen) { [repo] sending in
                let fields = try sending.decoded(MealPhotoFields.self)
                guard let part = sending.upload?.parts.first else { throw LocalWriteRefusal(message: "We couldn't read that photo.") }
                let photo: MealPhotoOut
                do {
                    photo = try await repo.api.uploadMealPhoto(sending.owner.familyId, fields.member_id, fields.logged_on, fields.meal,
                        idempotencyKey: sending.key,
                        MultipartPart(name: part.fieldName, filename: part.filename, contentType: part.contentType, data: part.bytes))
                } catch let api as ApiError where isDefiniteRefusal(api) {
                    // A definite refusal stored nothing: the panel stays editable under the same key,
                    // worded like the estimator's failure table. TWIN: Android EstimateTab upload.
                    throw LocalWriteRefusal(message: estimateErrorMessage(api))
                }
                await MainActor.run {
                    if photoSubmit.saving && photoSubmit.attempt == attempt && photoSubmit.snapshot == frozen { mealPhotoId = photo.id }
                }
                return .SYNCED
            }
            guard formWriteCurrent(frozen, repo: repo), photoSubmit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil { requestEstimate() }
        }
    }

    private func requestEstimate() {
        busy = true
        error = nil
        Task {
            do {
                let photoId = mealPhotoId
                let out = try await repo.api.estimateFood(
                    familyId,
                    FoodEstimateRequest(
                        member_id: memberId,
                        // Exactly one of the two — a photo supersedes the typed description.
                        description: photoId == nil ? descriptionText.blankToNil : nil,
                        meal_photo_id: photoId
                    )
                )
                drafts = out.items.map { EstimateDraft($0) }
                aiDisclosure = out.ai_disclosure
                proposed = true
            } catch {
                handleEstimateError(error)
            }
            busy = false
        }
    }

    private func confirm() {
        guard !busy, confirmValid else { return }
        let items = drafts.compactMap { $0.toItem() }
        guard items.count == drafts.count else { return }
        let captured = FoodEntryBatch(member_id: memberId, logged_on: day, meal: meal,
            meal_photo_id: mealPhotoId, entries: items)
        guard let snapshot = try? formWriteSnapshot(captured, owner: owner, submit: submit) else { return }
        dispatch(snapshot)
    }

    private var owner: WriteOwner { formWriteOwner(repo, familyId, memberId, "food-entries/batch") }

    /// A retained batch shows the confirm card on exactly the rows it sent; Retry resends it.
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard let sent = try? snapshot.decoded(FoodEntryBatch.self) else { return false }
        drafts = sent.entries.map { EstimateDraft(sent: $0) }
        mealPhotoId = sent.meal_photo_id
        proposed = true; error = nil
        retryAction = { dispatch(snapshot) }
        return true
    }

    private func dispatch(_ candidate: WriteSnapshot) {
        guard formWriteCurrent(candidate, repo: repo), let snapshot = submit.begin(snapshot: candidate) else { return }
        let attempt = submit.attempt
        retryAction = { dispatch(snapshot) }
        Task {
            let result = await runFormWrite(snapshot: snapshot) { frozen in
                _ = try await repo.api.logFoodBatch(frozen.owner.familyId,
                    idempotencyKey: frozen.key, bodyJson: frozen.bodyJson)
                return .SYNCED
            }
            // The shared late-answer guard: a batch hidden by a person switch became UNKNOWN.
            guard formWriteCurrent(snapshot, repo: repo), submit.settle(frozen: snapshot, attempt: attempt, result: result) else { return }
            if result.outcome != nil {
                saved = true
                retryAction = nil
                if let body = try? JSONDecoder().decode(FoodEntryBatch.self, from: Data(snapshot.bodyJson.utf8)) { onLogged(body) }
            }
        }
    }

    private func grantConsentAndRetry() {
        consentOpen = false
        busy = true
        Task {
            do {
                _ = try await repo.api.grantFoodPhotoConsent(familyId)
                busy = false
                estimate()
            } catch {
                self.error = estimateErrorMessage(error)
                busy = false
            }
        }
    }

    private func reset() {
        drafts = []
        proposed = false
        aiDisclosure = ""
        error = nil
        clearPhoto()
    }

    private func applyPhoto(_ jpeg: Data?) {
        guard !photoSubmit.editsLocked else { return }
        guard let jpeg, let image = UIImage(data: jpeg) else {
            error = "We couldn't read that photo."
            return
        }
        discardUploadedPhoto() // replacing a plate we already uploaded
        pendingPhoto = jpeg
        preview = image
        error = nil
    }

    private func clearPhoto() {
        // Another plate is a new attempt; an unresolved upload is hidden first (its late answer is
        // ignored — the canonical in-flight rule), and an orphan plate falls to the 24 h sweep.
        photoSubmit.parkForPersonSwitch()
        photoSubmit.clear()
        discardUploadedPhoto()
        pendingPhoto = nil
        preview = nil
    }

    /// Cancelling or replacing after an upload deletes the plate — an unreferenced photo would
    /// otherwise sit on the server until the 24 h sweep.
    private func discardUploadedPhoto() {
        guard submit.snapshot == nil else { return }
        guard let id = mealPhotoId, !saved else { return }
        mealPhotoId = nil
        Task { try? await repo.api.deleteMealPhoto(familyId, id) }
    }

    /// Consent and an unreadable image are the two failures with a next step; everything else
    /// is a message. A timeout or 5xx leaves the draft alone and never ends the session
    /// (Data/Offline/OfflinePolicy.swift).
    private func handleEstimateError(_ error: Error) {
        let api = error as? ApiError
        let detail = api?.detail ?? ""
        if api?.status == 409 && detail.contains("ai_photo_consent_required") {
            consentOpen = true
            return
        }
        if api?.status == 422 && detail.contains("image_unreadable") {
            clearPhoto()
            self.error = "We couldn't read that photo. Describe your meal instead."
            return
        }
        self.error = estimateErrorMessage(error)
    }
}

// TWIN: web FoodEstimateDialog ↔ Android ui/FoodEstimate.kt (same copy).
let PHOTO_UPLOADER_CONSENT_REQUIRED =
    "The person who added this photo hasn't agreed to send photos to the AI service. They can turn it on in their own settings, or describe the meal instead."

/// The failure table from the design, worded the same on every client. File-level (twin of Android
/// `estimateErrorMessage` in ui/FoodEstimate.kt) so the scan and malware rows are unit-tested.
func estimateErrorMessage(_ error: Error) -> String {
    let api = error as? ApiError
    let body = api?.body ?? ""
    // The scan answers (409 file_scan_pending / 410 file_blocked) keep their own copy, and the
    // scanner-unavailable 503 and a malware rejection must not be buried under the status rows below.
    if let api, let scan = scanErrorMessage(api.status, api.detail) { return scan }
    // The photo's uploader hasn't agreed — never the caller's consent prompt.
    if api?.status == 409 && api?.detail == "ai_photo_uploader_consent_required" { return PHOTO_UPLOADER_CONSENT_REQUIRED }
    if body.contains("malware_detected") { return "That photo failed a malware scan and wasn't saved." }
    if body.contains("malware_scanner_unavailable") {
        return "Couldn't scan the file for malware — please try again shortly."
    }
    switch api?.status ?? 0 {
    case 404: return POLICY_DENIED_MESSAGE
    case 413: return "That photo is too large — try another one."
    case 415: return "That file isn't an image we can read."
    case 422: return "We couldn't read that photo. Describe your meal instead."
    case 429: return "Try again in a moment."
    case 503: return "Photo estimation isn't available here. Describe your meal instead."
    default: return "Couldn't estimate that — try again."
    }
}

/// One proposed row, editable before it is saved. An unresolved fragment leads with what we
/// heard and starts blank, so it can't be saved as a silent zero.
private struct EstimateRowEditor: View {
    @Binding var draft: EstimateDraft
    let hasPhoto: Bool
    let onRemove: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if draft.unresolved {
                MutedText("We heard \"\(draft.raw_text)\" — what was it?")
            }
            Field("Food", text: $draft.name)
            HStack(spacing: 8) {
                DecimalField("Amount", text: $draft.quantity, error: nutritionNumberError(draft.quantity)) { _, _ in }
                Field("Unit", text: $draft.serving_unit)
            }
            HStack(spacing: 8) {
                DecimalField("Calories (kcal)", text: $draft.calories, error: nutritionNumberError(draft.calories)) { _, _ in }
                DecimalField("Protein (g)", text: $draft.protein, error: nutritionNumberError(draft.protein)) { _, _ in }
            }
            HStack(spacing: 8) {
                DecimalField("Carbs (g)", text: $draft.carbs, error: nutritionNumberError(draft.carbs)) { _, _ in }
                DecimalField("Fat (g)", text: $draft.fat, error: nutritionNumberError(draft.fat)) { _, _ in }
            }
            HStack {
                Pill(text: "Approx", tone: .MUTED)
                    .accessibilityLabel(foodSourceLabel(draft.source, hasPhoto: hasPhoto))
                Spacer()
                Button("Remove", action: onRemove)
                    .buttonStyle(.borderless)
                    .foregroundStyle(Color.brandDestructive)
                    .accessibilityLabel(
                        "Remove \(draft.name.isBlank ? "this row" : draft.name) from the estimate"
                    )
            }
            Divider().overlay(Color.brandBorder)
        }
    }
}

// --- the plate thumbnail on a diary row ------------------------------------

// ~2× the 36pt thumbnail at high density — a plate photo renders tiny on the row, so decoding
// it downsampled (the UI/MemberAvatar.swift pattern) keeps a diary day cheap.
private let MEAL_PHOTO_TARGET_PX = 144

// Process-lifetime cache keyed by photo id, bounded by count. Several rows of one meal share
// a plate, and the day re-renders on every refresh.
private let mealPhotoCache: NSCache<NSString, UIImage> = {
    let cache = NSCache<NSString, UIImage>()
    cache.countLimit = 64
    return cache
}()

/// The plate photo on a diary row — fetched through the authenticated, decrypted endpoint and
/// decoded downsampled. Renders nothing until the bytes arrive, so a row never jumps.
/// The "Approximate" marker on a diary row. Text, never colour alone (high-contrast mode is
/// binding), and its accessible label is the full provenance sentence from the shared twin.
/// Twin: Android `ui/FoodEstimate.kt` `ApproxChip`.
struct ApproxChip: View {
    let source: String?
    let hasPhoto: Bool

    var body: some View {
        Pill(text: "Approx", tone: .MUTED)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(foodSourceLabel(source, hasPhoto: hasPhoto))
    }
}

struct MealPhotoThumbnail: View {
    let repo: DossierMDRepository
    let familyId: String
    let mealPhotoId: String
    var size: CGFloat = 36

    @State private var image: UIImage?

    init(repo: DossierMDRepository, familyId: String, mealPhotoId: String, size: CGFloat = 36) {
        self.repo = repo
        self.familyId = familyId
        self.mealPhotoId = mealPhotoId
        self.size = size
        self._image = State(initialValue: mealPhotoCache.object(forKey: mealPhotoId as NSString))
    }

    var body: some View {
        Group {
            if let image {
                Image(uiImage: image)
                    .resizable()
                    .scaledToFill()
            } else {
                RoundedRectangle(cornerRadius: 8).fill(Color.brandMuted)
            }
        }
        .frame(width: size, height: size)
        .clipShape(RoundedRectangle(cornerRadius: 8))
        .accessibilityLabel("Photo of this meal")
        .task(id: mealPhotoId) { await fetchPhoto() }
    }

    private func fetchPhoto() async {
        if let cached = mealPhotoCache.object(forKey: mealPhotoId as NSString) {
            image = cached
            return
        }
        guard let bytes = try? await repo.api.mealPhoto(familyId, mealPhotoId) else { return }
        let decoded = await Task.detached(priority: .utility) {
            decodeSampledMealPhoto(bytes)
        }.value
        if let decoded {
            mealPhotoCache.setObject(decoded, forKey: mealPhotoId as NSString)
            image = decoded
        }
    }
}

/// Decode the plate bytes downsampled to roughly [MEAL_PHOTO_TARGET_PX] via an ImageIO
/// thumbnail, so a large photo never fully decodes into memory.
private func decodeSampledMealPhoto(_ bytes: Data) -> UIImage? {
    guard hasRasterSignature(bytes) else { return nil }
    let sourceOptions: [CFString: Any] = [kCGImageSourceShouldCache: false]
    guard let source = CGImageSourceCreateWithData(bytes as CFData, sourceOptions as CFDictionary) else {
        return nil
    }
    let thumbOptions: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: true,
        kCGImageSourceShouldCacheImmediately: true,
        kCGImageSourceThumbnailMaxPixelSize: MEAL_PHOTO_TARGET_PX,
    ]
    guard let cg = CGImageSourceCreateThumbnailAtIndex(source, 0, thumbOptions as CFDictionary) else {
        return nil
    }
    return UIImage(cgImage: cg)
}

// --- still capture -----------------------------------------------------------

/// Photograph the plate: the AVCaptureSession half of Screens/BarcodeScanner.swift with an
/// `AVCapturePhotoOutput` in place of the metadata output, so it reuses the camera permission
/// (`NSCameraUsageDescription`) that already names photographing. Denied or no camera falls
/// back to the library picker on the tab behind this sheet.
struct MealPhotoCaptureDialog: View {
    let onCaptured: (Data) -> Void
    let onDismiss: () -> Void

    @State private var authorization = AVCaptureDevice.authorizationStatus(for: .video)
    @StateObject private var camera = MealPhotoCamera()
    @State private var behindLock = false
    @Environment(\.openURL) private var openURL

    init(onCaptured: @escaping (Data) -> Void, onDismiss: @escaping () -> Void) {
        self.onCaptured = onCaptured
        self.onDismiss = onDismiss
    }

    /// Camera path available: permission granted AND the device actually has a camera (the
    /// simulator doesn't — the library picker is the only path there).
    private var hasCamera: Bool {
        authorization == .authorized && AVCaptureDevice.default(for: .video) != nil
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        if hasCamera && !behindLock {
                            MealPhotoCameraPreview(camera: camera)
                                .aspectRatio(4.0 / 3.0, contentMode: .fit)
                                .frame(maxWidth: .infinity)
                                .clipShape(RoundedRectangle(cornerRadius: 12))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 12)
                                        .stroke(Color.brandBorder, lineWidth: 1)
                                )
                                .accessibilityLabel("Camera viewfinder — point at your plate")
                            MutedText("Get the whole plate in frame, from above.")
                            Button { camera.capture() } label: {
                                Text("Capture").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                        } else if !hasCamera {
                            MutedText("Camera unavailable — choose a photo from your library instead.")
                            Button {
                                enableCamera()
                            } label: {
                                Text("Enable camera").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Photograph your plate")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss)
                }
            }
        }
        .presentationDetents([.medium, .large])
        // Lazy permission ask at the feature (PORTING.md) — the Android LaunchedEffect twin.
        .onAppear {
            if authorization == .notDetermined { requestCameraAccess() }
        }
        .onChange(of: camera.captured) { _, bytes in
            if let bytes { onCaptured(bytes) }
        }
        .tracksAppLock($behindLock)
        .onChange(of: behindLock) { _, locked in if locked { camera.stop() } }
        .onDisappear { camera.stop() }
    }

    private func requestCameraAccess() {
        AVCaptureDevice.requestAccess(for: .video) { granted in
            DispatchQueue.main.async {
                authorization = granted ? .authorized : .denied
            }
        }
    }

    /// A denied permission can only be changed in Settings, so the button deep-links there
    /// (or prompts when undecided) — the BarcodeScanner shape.
    private func enableCamera() {
        if authorization == .notDetermined {
            requestCameraAccess()
        } else if let url = URL(string: UIApplication.openSettingsURLString) {
            openURL(url)
        }
    }
}

/// Owns the capture session so the shutter button can fire it, and publishes the captured JPEG.
/// Nothing leaves the device here — the caller transcodes and uploads.
final class MealPhotoCamera: NSObject, ObservableObject, AVCapturePhotoCaptureDelegate {
    @Published var captured: Data? = nil

    private let session = AVCaptureSession()
    private let output = AVCapturePhotoOutput()
    // Session configuration/start/stop block — keep them off the main thread.
    private let sessionQueue = DispatchQueue(label: "com.dossiermd.meal-photo")
    private var configured = false

    func start(attachingTo view: MealPhotoPreviewView) {
        view.videoPreviewLayer.session = session
        sessionQueue.async { [self] in
            configureIfNeeded()
            if !session.isRunning { session.startRunning() }
        }
    }

    func stop() {
        sessionQueue.async { [session] in
            if session.isRunning { session.stopRunning() }
        }
    }

    func capture() {
        sessionQueue.async { [self] in
            guard session.isRunning else { return }
            output.capturePhoto(with: AVCapturePhotoSettings(), delegate: self)
        }
    }

    /// Back camera in, still photo out.
    private func configureIfNeeded() {
        guard !configured else { return }
        configured = true
        session.beginConfiguration()
        defer { session.commitConfiguration() }
        session.sessionPreset = .photo
        guard
            let device = AVCaptureDevice.default(for: .video),
            let input = try? AVCaptureDeviceInput(device: device),
            session.canAddInput(input),
            session.canAddOutput(output)
        else { return }
        session.addInput(input)
        session.addOutput(output)
    }

    func photoOutput(
        _ output: AVCapturePhotoOutput,
        didFinishProcessingPhoto photo: AVCapturePhoto,
        error: Error?
    ) {
        guard let data = photo.fileDataRepresentation() else { return }
        DispatchQueue.main.async { [weak self] in self?.captured = data }
    }
}

/// A UIView whose backing layer IS the capture preview layer (resizes with the view).
final class MealPhotoPreviewView: UIView {
    override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
    var videoPreviewLayer: AVCaptureVideoPreviewLayer {
        layer as! AVCaptureVideoPreviewLayer
    }
}

/// The live preview, bound to the view lifecycle.
private struct MealPhotoCameraPreview: UIViewRepresentable {
    let camera: MealPhotoCamera

    func makeUIView(context: Context) -> MealPhotoPreviewView {
        let view = MealPhotoPreviewView()
        view.videoPreviewLayer.videoGravity = .resizeAspectFill
        camera.start(attachingTo: view)
        return view
    }

    func updateUIView(_ uiView: MealPhotoPreviewView, context: Context) {}
}
