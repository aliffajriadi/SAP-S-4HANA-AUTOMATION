If Not IsObject(application) Then
   Set SapGuiAuto  = GetObject("SAPGUI")
   Set application = SapGuiAuto.GetScriptingEngine
End If
If Not IsObject(connection) Then
   Set connection = application.Children(0)
End If
If Not IsObject(session) Then
   Set session    = connection.Children(0)
End If
If IsObject(WScript) Then
   WScript.ConnectObject session,     "on"
   WScript.ConnectObject application, "on"
End If
session.findById("wnd[0]").maximize
session.findById("wnd[0]/tbar[0]/okcd").text = "/nZPP_UPLOAD_GI_GR_PRO"
session.findById("wnd[0]").sendVKey 0
session.findById("wnd[0]/usr/chkCB_TEST").selected = false
session.findById("wnd[0]/usr/ctxtP_FILE").text = "C:\Users\alif.fajriadi\Desktop\AUTOMATION CREATE PRO\templates\PP003.xlsx"
session.findById("wnd[0]/usr/chkCB_TEST").setFocus
session.findById("wnd[0]").sendVKey 0
session.findById("wnd[0]").sendVKey 8
