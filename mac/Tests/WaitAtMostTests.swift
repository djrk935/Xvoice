import Synchronization
import Testing
@testable import VoiceStudioKit

/// What the page did, as the test sees it.
@MainActor private final class Page {
    var answered = false
}

@MainActor @Suite(.timeLimit(.minutes(1))) struct WaitAtMostTests {
    @Test func quickCallReturnsAtOnce() async {
        let page = Page()
        await waitAtMost(.seconds(3600), on: ContinuousClock()) { page.answered = true }
        #expect(page.answered)
    }

    @Test func hungCallReturnsAtTheDeadline() async {
        let clock = TestClock()
        let (answer, answered) = AsyncStream<Void>.makeStream()
        let page = Page()
        await waitAtMost(.seconds(2), on: clock) { for await _ in answer {}; page.answered = true }
        #expect(clock.elapsed.withLock { $0 } == .seconds(2))
        #expect(!page.answered)
        answered.finish()
    }

    @Test func lateEndAfterTheDeadlineChangesNothing() async {
        let clock = TestClock()
        let (answer, answered) = AsyncStream<Void>.makeStream()
        let page = Page()
        await waitAtMost(.seconds(2), on: clock) { for await _ in answer {}; page.answered = true }
        answered.finish()  // the wait ended at the deadline: the call's own end must not end it a second time
        #expect(await until { page.answered })
    }
}
