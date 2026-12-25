{ pkgs ? import <nixpkgs> {} }:

let
  source = builtins.path {
    path = ./.;
    name = "fsr-game-hub-source";
    filter = path: type:
      (type == "directory" && !(builtins.elem (builtins.baseNameOf path) [ ".git" "__pycache__" ]))
      || pkgs.lib.hasSuffix ".py" path;
  };
  native = pkgs.stdenv.mkDerivation {
    name = "fsr-game-hub-native";
    src = pkgs.lib.cleanSourceWith { src = ./native; filter = path: type: baseNameOf path != "build"; };
    nativeBuildInputs = [ pkgs.glslang ];
    buildInputs = [ pkgs.vulkan-headers pkgs.vulkan-loader ];
    installPhase = "install -Dt $out build/libfsr-game-hub.so build/fgh-lab";
  };
  python = pkgs.python3.withPackages (ps: [ ps.pyside6 ]);
in
pkgs.writeShellScriptBin "fsr-game-hub" ''
  unset QT_PLUGIN_PATH QT_QPA_PLATFORM_PLUGIN_PATH QML2_IMPORT_PATH QML_IMPORT_PATH
  export FSR_GAME_HUB_NATIVE=${native}
  export FSR_GAME_HUB_RNNOISE=${pkgs.rnnoise-plugin.ladspa}/lib/ladspa
  exec ${python}/bin/python3 ${source}/app.py "$@"
''
