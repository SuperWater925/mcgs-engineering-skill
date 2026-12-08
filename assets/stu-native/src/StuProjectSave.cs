using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

namespace McgsInternalBridge {
    public static partial class EngineEntry {
        private const string ProjectSaveAction = "project-save";

        private sealed partial class StuDocument {
            [UnmanagedFunctionPointer(CallingConvention.ThisCall)]
            private delegate void SaveDeviceModule(IntPtr modifiable);
            [UnmanagedFunctionPointer(CallingConvention.ThisCall)]
            private delegate void SetDeviceModifiableFlag(IntPtr modifiable, byte dirty);

            internal void ApplyProjectSave(object rawOptions, Dictionary<string, object> result) {
                result["write_attempted"] = false;
                result["native_result_may_be_partial"] = false;
                result["device_module_saved"] = false;
                result["data_module_saved"] = false;
                result["project_saved"] = false;
                result["automatic_retry"] = false;
                result["operation_phase"] = "validate_preimage";
                try {
                    VerifyFeature(Abi, ProjectSaveAction);
                    var options = rawOptions == null ? new Dictionary<string, object>() : StuNativeProfile.Map(rawOptions);
                    foreach (string key in options.Keys)
                        Require(key == "save_device" || key == "save_data" || key == "force",
                            "Stu project-save accepts optional save_device, save_data and force.");
                    bool force = ReadBoolOption(options, "force", false);
                    bool forceDevice = force || ReadBoolOption(options, "save_device", false);
                    bool forceData = force || ReadBoolOption(options, "save_data", false);

                    PersistProject(forceDevice, forceData, true, force, result);
                    result["operation_phase"] = "complete";
                    bool anySaved = Object.Equals(result["device_module_saved"], true) ||
                                    Object.Equals(result["data_module_saved"], true) ||
                                    Object.Equals(result["project_saved"], true);
                    result["status"] = anySaved ? "project_saved" : "already_clean";
                } catch (InvalidOperationException error) {
                    FailPageWrite(result, error);
                }
            }

            private void PersistProject(bool forceDevice, bool forceData, bool saveRoot, bool forceRoot,
                Dictionary<string, object> result) {
                context.RequireProject();
                IntPtr devMgr = DeviceManager();
                IntPtr devDoc = DeviceDocument(devMgr);
                IntPtr devMod = IntPtr.Add(devMgr, Abi.Offset("device_manager_modifiable"));
                Abi.CheckTable(devMod, "device_modifiable");
                Abi.CheckSlot(devMod, "device_modifiable", 2, "device_save_data");
                Abi.CheckSlot(devMod, "device_modifiable", 3, "device_set_modified");
                Abi.CheckSlot(devDoc, "lifecycle_device_document", 26, "lifecycle_root_is_modified");
                Abi.CheckSlot(devDoc, "lifecycle_device_document", 27, "device_doc_set_modified");
                Abi.CheckSlot(devDoc, "lifecycle_device_document", 83, "device_doc_save_data");

                IntPtr dataMgr = DataManager();
                IntPtr dataSvc = IntPtr.Add(dataMgr, Abi.Offset("data_manager_service"));
                Abi.CheckSlot(dataSvc, "data_service", 2, "save_data_module");
                Abi.CheckSlot(dataSvc, "data_service", 40, "set_data_module_dirty");
                Abi.CheckSlot(dataSvc, "data_service", 42, "prepare_data_save");

                Abi.CheckSlot(context.Root, "root", 26, "lifecycle_root_is_modified");
                Abi.CheckSlot(context.Root, "root", 27, "set_root_modified");
                Abi.CheckSlot(context.Root, "root", 34, "save_root");

                var isModified = Abi.Bind<LifecycleIsModified>("lifecycle_root_is_modified");
                var saveDevice = Abi.Bind<SaveDeviceModule>("device_save_data");
                var setDeviceMod = Abi.Bind<SetDeviceModifiableFlag>("device_set_modified");
                var setDataDirty = Abi.Bind<SetDeviceModifiableFlag>("set_data_module_dirty");
                var saveData = Abi.Bind<SaveDataModule>("save_data_module");
                var setRootMod = Abi.Bind<SetNativeFlag>("set_root_modified");
                var storeRoot = Abi.Bind<SaveRoot>("save_root");

                bool devDirtyBefore = isModified(devDoc) != 0;
                bool dataDirtyBefore = DataDirty(dataMgr) != 0;
                bool rootDirtyBefore = isModified(context.Root) != 0 || context.Word(context.Root, "document_dirty") != 0;
                result["device_dirty_before"] = devDirtyBefore;
                result["data_dirty_before"] = dataDirtyBefore;
                result["root_dirty_before"] = rootDirtyBefore;

                bool didDev = false;
                if (forceDevice || devDirtyBefore) {
                    result["read_only"] = false;
                    result["write_attempted"] = true;
                    result["operation_phase"] = "save_device_module";
                    setDeviceMod(devMod, 1);
                    Require(isModified(devDoc) == 1, "Stu did not mark the device document modified before saving.");
                    saveDevice(devMod);
                    if (isModified(devDoc) != 0) {
                        // When no device view is open, C0DocDev::SaveData persists WndDevice without clearing m_bModified.
                        setDeviceMod(devMod, 0);
                    }
                    Require(isModified(devDoc) == 0, "Stu device document remained modified after save.");
                    didDev = true;
                    result["device_module_saved"] = true;
                }

                bool didData = false;
                if (forceData || dataDirtyBefore) {
                    result["read_only"] = false;
                    result["write_attempted"] = true;
                    result["operation_phase"] = "save_data_module";
                    if (!dataDirtyBefore) setDataDirty(dataSvc, 1);
                    bool moduleSaved = saveData(dataSvc);
                    result["native_data_module_save_return"] = moduleSaved;
                    Require(moduleSaved && DataDirty(dataMgr) == 0, "The original Stu real-time database did not save.");
                    didData = true;
                    result["data_module_saved"] = true;
                }

                if (saveRoot && (forceRoot || didDev || didData || rootDirtyBefore)) {
                    result["read_only"] = false;
                    result["write_attempted"] = true;
                    result["operation_phase"] = "save_root";
                    setRootMod(context.Root, 1);
                    Require(context.Word(context.Root, "document_dirty") == 1, "Stu did not mark the original root modified.");
                    IntPtr filename = Marshal.StringToHGlobalUni(context.Project);
                    try {
                        int saved = storeRoot(context.Root, filename);
                        result["native_root_save_return"] = saved;
                        Require(saved == 1 && context.Word(context.Root, "document_dirty") == 0 && isModified(context.Root) == 0,
                            "The original Stu root did not save cleanly.");
                    } finally {
                        Marshal.FreeHGlobal(filename);
                    }
                    result["project_saved"] = true;
                }

                result["device_dirty_after"] = isModified(devDoc) != 0;
                result["data_dirty_after"] = DataDirty(dataMgr) != 0;
                result["root_dirty_after"] = isModified(context.Root) != 0 || context.Word(context.Root, "document_dirty") != 0;
            }
        }
    }
}
