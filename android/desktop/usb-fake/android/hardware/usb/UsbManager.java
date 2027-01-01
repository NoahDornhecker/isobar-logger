package android.hardware.usb;
import java.util.HashMap;
public class UsbManager { public final HashMap<String, UsbDevice> devices = new HashMap<>(); public UsbDeviceConnection next;
  public HashMap<String, UsbDevice> getDeviceList() { return devices; } public UsbDeviceConnection openDevice(UsbDevice d) { return next; } }
