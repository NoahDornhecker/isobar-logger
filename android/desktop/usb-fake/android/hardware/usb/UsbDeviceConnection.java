package android.hardware.usb;
import java.util.*;
/** The device sends with send(); packets go to the waiting requests in order, and are lost if there is none. */
public class UsbDeviceConnection {
  public final List<String> errors = Collections.synchronizedList(new ArrayList<>()), control = Collections.synchronizedList(new ArrayList<>());
  public final StringBuffer received = new StringBuffer();
  public volatile boolean closed; boolean unplugged; public int waiting; public final Set<Integer> claimed = new HashSet<>();
  private final ArrayDeque<UsbRequest> queued = new ArrayDeque<>(), done = new ArrayDeque<>();
  public boolean claimInterface(UsbInterface i, boolean force) { claimed.add(i.id); return true; }
  public boolean releaseInterface(UsbInterface i) { return claimed.remove(i.id); }
  public int controlTransfer(int type, int req, int value, int index, byte[] b, int n, int ms) { if (closed) errors.add("control after close"); control.add(req + ":" + value + ":" + index); return n; }
  public int bulkTransfer(UsbEndpoint e, byte[] b, int off, int n, int ms) { if (closed) errors.add("write after close"); if (unplugged) return -1; int k = Math.min(n, 64); received.append(new String(b, off, k)); return k; }
  synchronized boolean queue(UsbRequest r, java.nio.ByteBuffer b, int n) { if (closed) { errors.add("queue after close"); return false; } if (unplugged) return false; r.buf = b; r.len = n; r.pending = true; queued.add(r); return true; }
  synchronized boolean cancel(UsbRequest r) { if (!queued.remove(r)) return false; done.add(r); notifyAll(); return true; }
  /** One packet of the device. A request ends with a short packet or when its buffer is full. False: none is waiting, the device has to hold the packet back. */
  public synchronized boolean send(byte[] d) { UsbRequest r = queued.peek(); if (r == null) return false; r.buf.put(d); if (d.length < 64 || r.buf.position() >= r.len) { queued.poll(); done.add(r); notifyAll(); } return true; }
  /** The host asks the device for data, whether it has any or not. */
  public synchronized boolean polling() { return !queued.isEmpty(); }
  public synchronized void unplug() { unplugged = true; while (!queued.isEmpty()) done.add(queued.poll()); notifyAll(); }
  public UsbRequest requestWait() { synchronized (this) { waiting++; try { while (done.isEmpty()) { if (closed || unplugged) return null; wait(); } UsbRequest r = done.poll(); r.pending = false; return r; } catch (InterruptedException e) { return null; } finally { waiting--; } } }
  public synchronized void close() { if (waiting > 0) errors.add("closed while a thread waits in the kernel"); if (closed) errors.add("closed twice"); closed = true; }
}
