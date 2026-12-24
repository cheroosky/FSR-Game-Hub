{ pkgs ? import <nixpkgs> {} }:

let
  source = builtins.path {
    path = ./.;
    name = "fsr-game-hub-source";
    filter = path: type:
      (type == "directory" && !(builtins.elem (builtins.baseNameOf path) [ ".git" "__pycache__" ]))
      || pkgs.lib.hasSuffix ".py" path;
  };
  python = pkgs.python3.withPackages (ps: [ ps.pyside6 ]);
in
pkgs.writeShellScriptBin "fsr-game-hub" ''
  unset QT_PLUGIN_PATH QT_QPA_PLATFORM_PLUGIN_PATH QML2_IMPORT_PATH QML_IMPORT_PATH
  export PATH="${pkgs.lib.makeBinPath [ pkgs.p7zip ]}:$PATH"
  exec ${python}/bin/python3 ${source}/app.py "$@"
''
