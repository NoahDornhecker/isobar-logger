package android.hardware.usb;
import java.nio.ByteBuffer;
public class UsbRequest {
  UsbDeviceConnection c; Object data; ByteBuffer buf; int len; boolean pending, closed;
  public boolean initialize(UsbDeviceConnection c, UsbEndpoint e) { this.c = c; return e.dir == 128; }
  public void setClientData(Object o) { data = o; } public Object getClientData() { return data; }
  public boolean queue(ByteBuffer b, int n) { if (closed) throw new IllegalStateException("closed"); if (b.position() != 0) throw new IllegalStateException("position " + b.position()); return c.queue(this, b, n); }
  public boolean cancel() { return c.cancel(this); }
  public void close() { if (pending) c.errors.add("request closed while the kernel had it"); closed = true; }
}
