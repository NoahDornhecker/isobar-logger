import java.io.*;
import java.util.*;
import java.util.zip.*;
import org.objectweb.asm.*;

/**
 * Adds the declarations of the few newer Android methods that the app calls to an older android.jar (API 23, as Ubuntu ships
 * it), so that the sources compile against it. Only for compiling: the real methods are on the phone.
 */
public class ApiStubs implements Opcodes {
    static final Map<String, String[][]> ADD = new LinkedHashMap<>();
    static {
        ADD.put("android/content/Context", new String[][] {{"startForegroundService", "(Landroid/content/Intent;)Landroid/content/ComponentName;", "abstract"},
            {"registerReceiver", "(Landroid/content/BroadcastReceiver;Landroid/content/IntentFilter;I)Landroid/content/Intent;", "abstract"}});
        ADD.put("android/content/ContextWrapper", new String[][] {{"startForegroundService", "(Landroid/content/Intent;)Landroid/content/ComponentName;", ""},
            {"registerReceiver", "(Landroid/content/BroadcastReceiver;Landroid/content/IntentFilter;I)Landroid/content/Intent;", ""}});
        ADD.put("android/app/Service", new String[][] {{"startForeground", "(ILandroid/app/Notification;I)V", "final"}});
        ADD.put("android/app/NotificationManager", new String[][] {{"createNotificationChannel", "(Landroid/app/NotificationChannel;)V", ""}});
        ADD.put("android/app/Notification$Builder", new String[][] {{"<init>", "(Landroid/content/Context;Ljava/lang/String;)V", ""},
            {"setForegroundServiceBehavior", "(I)Landroid/app/Notification$Builder;", ""}});
        ADD.put("android/webkit/WebViewClient", new String[][] {{"onRenderProcessGone", "(Landroid/webkit/WebView;Landroid/webkit/RenderProcessGoneDetail;)Z", ""},
            {"shouldOverrideUrlLoading", "(Landroid/webkit/WebView;Landroid/webkit/WebResourceRequest;)Z", ""}});
    }

    static void method(ClassVisitor cw, String name, String desc, String kind) {
        int flags = ACC_PUBLIC | (kind.equals("abstract") ? ACC_ABSTRACT : 0) | (kind.equals("final") ? ACC_FINAL : 0);
        MethodVisitor m = cw.visitMethod(flags, name, desc, null, null);
        if (!kind.equals("abstract")) {
            m.visitCode();
            m.visitTypeInsn(NEW, "java/lang/RuntimeException");
            m.visitInsn(DUP);
            m.visitMethodInsn(INVOKESPECIAL, "java/lang/RuntimeException", "<init>", "()V", false);
            m.visitInsn(ATHROW);
            m.visitMaxs(2, 10);
        }
        m.visitEnd();
    }

    static byte[] type(String name, int flags, String[][] methods, String[][] ints) {
        ClassWriter cw = new ClassWriter(0);
        cw.visit(V1_7, ACC_PUBLIC | ACC_SUPER | flags, name, null, "java/lang/Object", null);
        for (String[] m : methods) method(cw, m[0], m[1], "");
        cw.visitEnd();
        return cw.toByteArray();
    }

    public static void main(String[] a) throws Exception {
        try (ZipFile in = new ZipFile(a[0]); ZipOutputStream out = new ZipOutputStream(new FileOutputStream(a[1]))) {
            for (Enumeration<? extends ZipEntry> e = in.entries(); e.hasMoreElements();) {
                ZipEntry z = e.nextElement();
                if (!z.getName().endsWith(".class")) continue;
                byte[] b = in.getInputStream(z).readAllBytes();
                String name = z.getName().substring(0, z.getName().length() - 6);
                String[][] add = ADD.get(name);
                boolean manager = name.equals("android/app/NotificationManager");
                if (add != null) {
                    ClassWriter cw = new ClassWriter(0);
                    new ClassReader(b).accept(new ClassVisitor(ASM9, cw) {
                        @Override public void visitEnd() {
                            for (String[] m : add) method(this, m[0], m[1], m[2]);
                            if (manager) {
                                visitField(ACC_PUBLIC | ACC_STATIC | ACC_FINAL, "IMPORTANCE_LOW", "I", null, 2).visitEnd();
                                visitField(ACC_PUBLIC | ACC_STATIC | ACC_FINAL, "IMPORTANCE_HIGH", "I", null, 4).visitEnd();
                            }
                            super.visitEnd();
                        }
                    }, 0);
                    b = cw.toByteArray();
                }
                out.putNextEntry(new ZipEntry(z.getName()));
                out.write(b);
            }
            out.putNextEntry(new ZipEntry("android/app/NotificationChannel.class"));
            out.write(type("android/app/NotificationChannel", ACC_FINAL, new String[][] {{"<init>", "(Ljava/lang/String;Ljava/lang/CharSequence;I)V"}}, null));
            out.putNextEntry(new ZipEntry("android/webkit/RenderProcessGoneDetail.class"));
            out.write(type("android/webkit/RenderProcessGoneDetail", ACC_ABSTRACT, new String[][] {{"didCrash", "()Z"}}, null));
        }
    }
}
