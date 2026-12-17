import Foundation

enum TalkRoute {
    case control, foreground, unavailable

    /// A shortcut's turn records only with its Live Activity up (iOS ends the app otherwise). A press in the app, or on
    /// the floating agent whose microphone is already open, needs none.
    static func canRecord(shortcut: Bool, foreground: Bool, live: Bool, micHeld: Bool) -> Bool {
        live || (!shortcut && (foreground || micHeld))
    }

    static func start(canControl: Bool, enabled: Bool, activityActive: Bool) -> Self {
        guard enabled else { return .unavailable }
        guard canControl else { return .foreground }
        return activityActive ? .control : .unavailable
    }

    /// Text turns do not record audio, so Live Activities are optional (e.g. slim builds without WidgetExtension).
    static func startText(canControl: Bool) -> Self {
        canControl ? .control : .foreground
    }
}

extension TalkPhase {
    var title: String {
        switch self {
        case .idle: String(localized: "Talk")
        case .preparing: String(localized: "Getting ready")
        case .listening: String(localized: "Speak now")
        case .sending: String(localized: "Sending to Muse")
        case .thinking: String(localized: "Thinking")
        case .answering: String(localized: "Answering")
        }
    }

    var hint: String {
        switch self {
        case .idle: String(localized: "Press the round button to talk")
        case .listening: String(localized: "When you finish speaking, it is sent. Press again to send right away.")
        default: String(localized: "Press again to end the conversation")
        }
    }

    /// The talk screen in the app has its own buttons, so "press again" (meant for the round button) points at nothing there.
    func inAppDetail(_ status: String) -> String {
        guard status == hint else { return status }
        switch self {
        case .idle: return hint
        case .listening: return String(localized: "When you finish speaking, it is sent.")
        default: return String(localized: "“End” ends the conversation.")
        }
    }

    var symbol: String {
        switch self {
        case .idle: "mic.fill"
        case .preparing: "hourglass"
        case .listening: "mic.fill"
        case .sending: "arrow.up.circle.fill"
        case .thinking: "ellipsis.bubble.fill"
        case .answering: "speaker.wave.2.fill"
        }
    }

    var afterTranscript: Self { self == .sending ? .thinking : self }

    /// Only "speak now" gets a banner over another app. Later states come while Muse works the screen, where a banner
    /// would land in what it reads and clicks; the spoken reply tells those states anyway.
    func banner(inBackground: Bool) -> Bool {
        inBackground && self == .listening
    }

    func meter(_ level: Double) -> Int {
        self == .listening ? Int((min(1, max(0, level)) * 4).rounded()) : 0
    }
}
