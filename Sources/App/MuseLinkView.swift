#if !LAB_PAD
import SwiftUI
import UniformTypeIdentifiers

extension MuseBridge {
    var summaryText: LocalizedStringKey {
        connected ? "Connected" : paired ? "Connects only while waiting or talking" : "Not connected yet"
    }
}

struct MuseLinkView: View {
    static var nameNotice: String { String(localized: "Muse sees this iPhone as “\(MuseBridge.displayName)”.") }
    @ObservedObject var muse: MuseBridge
    /// Waiting or at work: the link may be looked at but not undone or replaced until "止める".
    let busy: Bool
    @State private var pairingJSON = ""
    @State private var problem: String?
    @State private var importingFile = false
    @State private var confirmCall = false
    @State private var confirmForget = false

    var body: some View {
        Form {
            Group {
                Section {
                    Text(muse.summaryText)
                    DisclosureGroup("Details") {
                        Group {
                            Text(muse.status)
                            if !muse.nodeId.isEmpty { Text(verbatim: "Node ID: \(muse.nodeId)") }
                            if !muse.lastCommand.isEmpty { Text("Last command: \(muse.lastCommand)") }
                        }.font(Theme.Typography.raw).foregroundStyle(Theme.ink2)
                    }
                } header: { SectionHeading(code: "01  status", title: "Right now") }
                Section {
                    if muse.paired {
                        Button { muse.connect() } label: { ActionRow("Check the connection") }
                        Group {
                            Button("Unlink…", role: .destructive) { confirmForget = true }
                            DisclosureGroup("Replace the link details") { editor }
                        }.disabled(busy || muse.probingCall)
                    } else { editor.disabled(busy) }
                } header: {
                    if !muse.paired { SectionHeading(code: "02  link", title: "Import the link details") }
                } footer: { Text(busy ? String(localized: "Until “Stop” is pressed, the link cannot be undone or replaced.") + "\n" + Self.nameNotice : Self.nameNotice).foregroundStyle(Theme.ink2) }
                Section {
                    Button {
                        confirmCall = true
                    } label: {
                        if muse.probingCall { ProgressView("Checking calls…") }
                        else { ActionRow("Check whether Muse calls work") }
                    }
                    .disabled(!muse.paired || busy || muse.probingCall)
                    .confirmationDialog("A call with Muse on another device will be cut off. Check anyway?", isPresented: $confirmCall, titleVisibility: .visible) {
                        Button("Check") { Task { _ = await muse.probeCall() } }
                        Button("Not now", role: .cancel) {}
                    }
                    if let callResult = muse.lastCallProbe { Text(callResult.text).font(.footnote) }
                } header: {
                    SectionHeading(code: "03  call", title: "Calls (trial)")
                } footer: {
                    Text("A call with Muse on another device is cut off. No voice or screen is sent, and the call is hung up as soon as it starts.").foregroundStyle(Theme.ink2)
                }
            }.listRowBackground(Theme.surface)
        }
        .navigationTitle("Connect Muse")
        .tint(Theme.ink).scrollContentBackground(.hidden).background(Theme.paper)
        .confirmationDialog("Once unlinked, Muse cannot use this iPhone until the link details are imported again", isPresented: $confirmForget, titleVisibility: .visible) {
            Button("Unlink", role: .destructive) { muse.forget() }
            Button("Not now", role: .cancel) {}
        }
        .fileImporter(isPresented: $importingFile, allowedContentTypes: [.json, .plainText], allowsMultipleSelection: false) { result in
            switch result {
            case .success(let urls):
                guard let url = urls.first else { return }
                problem = muse.importPairingFile(at: url)
                if problem == nil { pairingJSON = "" }
            case .failure:
                problem = String(localized: "Could not read the selected file")
            }
        }
    }

    @ViewBuilder private var editor: some View {
        Text("Import muse-pairing.json from Files, paste its JSON below, or send it from a Mac with Scripts/device.sh muse-stage.")
            .font(.footnote)
        Button { importingFile = true } label: { ActionRow("Choose muse-pairing.json…") }
        TextEditor(text: $pairingJSON).font(Theme.Typography.raw).frame(minHeight: 110)
            .textInputAutocapitalization(.never).autocorrectionDisabled()
        if let problem { Text(problem).font(.caption).foregroundStyle(Theme.caution) }
        Button("Import") {
            problem = muse.importPairingJSON(pairingJSON)
            if problem == nil { pairingJSON = "" }
        }.disabled(pairingJSON.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
    }
}
#endif
