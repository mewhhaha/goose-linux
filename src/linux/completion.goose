// One DD completion domain per event-loop process. The owner initializes
// before spawning producers. Each fork inherits a reference to the same
// eventfd. Only the owner may drain. Queue records carry the payload.
namespace completion;

import linux.fd;
import linux.wakeup;

var event: i64 = -1;

// Called on initialization and before scanning all result queues. A single
// non-semaphore read clears every signal delivered before the read. A racing
// publish after the read remains pollable even if this scan consumes it.
fn descriptor() -> i64 {
    if event < 0 {
        event = linux::wakeup();
        return event;
    }
    let rc = linux::drain(event);
    return if rc < 0 { rc } else { event };
}

// Publish the owned record first. The runner retries EINTR. EAGAIN on a
// saturated eventfd is success because it already guarantees readability.
fn signal() -> i64 { linux::notify(event) }

// Join or reap every producer before releasing the owner's copy. Never
// retry close or allow a late signal to touch a recycled descriptor.
fn shutdown() -> i64 {
    let fd = event;
    event = -1;
    return linux::close(fd);
}
