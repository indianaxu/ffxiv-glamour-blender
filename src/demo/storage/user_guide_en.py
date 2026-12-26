"""English operating guide for the desktop Fitting Room."""

SECTIONS = (
    ('quick-start', 'Quick Start'), ('resources', 'Resources and Loading'), ('characters', 'Character Appearance'),
    ('equipment', 'Trying On Gear'), ('weapons', 'Weapon Preview'), ('monsters', 'Monster Preview'), ('pets', 'Pet Preview'), ('search', 'Search and Favorites'),
    ('sets', 'Matching Gear'), ('dyes', 'Dyeing Gear'), ('camera', 'Camera and Stance'),
    ('split-preview', 'Split Preview'), ('pose-files', 'Pose Files'), ('head-eyes', 'Head and Eyes'),
    ('emotes', 'Emotes'), ('fashion', 'Fashion Accessories'), ('mounts', 'Mounts'), ('studio', 'Studio Lighting'),
    ('templates', 'Glamour Plates'), ('share-image', 'Share Images'), ('components', 'Components'),
    ('storage', 'Storage and Updates'),
)

GUIDE = '''
<a name="quick-start"></a><h1>Glamour Dresser · User Guide</h1>
<p>Try on gear and edit character appearances offline. You can preview items even if you do not own them in the game.</p>
<ol>
<li>Choose your game installation, import a resource pack, or enter a resource URL.</li>
<li>Open <b>Characters</b> to use the included test character, create a preset, or import an appearance DAT file.</li>
<li>Choose a gear slot on the left and click an item to try it on.</li>
<li>Use the right panel to dye or hide items. Drag the preview to rotate the camera.</li>
<li>Choose <b>Save Plate</b> to save the outfit.</li>
</ol>
<p>Use the contents on the left to jump to a section. <b>Ctrl+F</b> opens search. <b>Enter</b> or <b>F3</b> goes to the next match, and adding <b>Shift</b> goes to the previous match. <b>Esc</b> closes search.</p>

<a name="resources"></a><h2>Resources and Loading</h2>
<ul>
<li><b>Game directory.</b> Choose your China or Global FFXIV install. You can select the folder containing <code>game</code> or the <code>game</code> folder itself. The app reads the game files in place.</li>
<li><b>Import resource pack.</b> Select a <code>.ff14resources</code> file and wait for verification and import. The imported pack can be used without the game installed.</li>
<li><b>Online resources.</b> Enter the resource base URL. Downloads are saved to disk and reused. Newly requested assets may take time to load.</li>
</ul>
<p>To switch resources later, open <b>Settings → Resources</b>, then select <b>Save and apply</b>. Each source type remembers its last entry. A supported local installation can also export a compact resource pack.</p>
<p>Under <b>Settings → Resources → 8.0 Benchmark Resources</b>, select your Evercold Benchmark folder or a dedicated ZIP that includes gear. Benchmark gear appears in the regular gear list. Select the <b>8.0</b> tag to filter the current slot. Items without native names and icons display their model IDs. Dyeing is available only when dye data has been confirmed. After trying on an item, look for it in the corresponding slot on the right. If you move the ZIP, select it again. Clear the path to disable the benchmark assets.</p>
<p>Import older presets as usual. With the benchmark resources loaded, enable <b>Use 8.0 appearance</b> in <b>Edit Appearance</b> to upgrade the current local preset to v9. The original DAT stays intact. An upgraded file cannot be imported into the current retail client. You can also import a benchmark DAT or choose the benchmark format when creating a preset.</p>
<p>Under <b>Facial Details</b>, adjust the eye shape, iris, pupil size and brightness supported by the current character. Eyebrows and eyelashes each have a color palette and a <b>Match Hair Color</b> switch. Mouth shape, lip contour, lip color, intensity and gloss have separate controls. Each face paint layer has its own pattern, color, opacity and mirror setting. Select the benchmark folder or rebuild your benchmark ZIP to load the lip contour and brow and lash textures.</p>
<p>For 8.0 presets, skin, hair, highlights and both eyes offer preset palettes and full-color selection with hue, saturation, brightness and HEX input. Turning off <b>Enable Highlights</b> links the highlights to the base hair color. Turning off <b>Heterochromia</b> gives both eyes the same color.</p>
<p>Interface language defaults to the system language. Choose a language on the first-run screen or in Settings. Gear with an official name matching both catalogs can be searched in either language.</p>

<a name="characters"></a><h2>Character Appearance</h2>
<p>In <b>Characters</b>, select a preset and choose <b>Use This Character</b>. Use <b>New preset</b> to choose a race, gender, and clan, or <b>Import preset</b> to copy a saved DAT file into the app. Deleting a preset removes the app's copy. Keep at least one preset.</p>
<p><b>Edit Appearance</b> lets you adjust features and colors. Live Preview is on by default. With it off, choose <b>Update Model</b> to preview. Color pickers stay open while you select colors and move the camera. Wheel scrolling moves the page without changing body sliders.</p>
<p>Use <b>Save Preset</b> to keep your changes. <b>Revert Unsaved Changes</b> restores the appearance from the saved DAT and keeps your gear, dyes, and camera. Gender is fixed for an existing preset.</p>
<p>Hairstyles follow the game's IDs and can be searched by ID or name. The list includes unlockable styles available to the selected race, gender, and face. Select a lip color intensity of None, Light, or Dark. For face paint, select a pattern, then choose Light or Dark and a color. Choose the None pattern to remove it.</p>
<h3>Using a preset in FFXIV</h3>
<p>Save the preset. Copy its DAT file from <code>用户数据/presets</code> into the folder where your client saves <code>FFXIV_CHARA_*.dat</code>. This is usually under <code>Documents/My Games/FINAL FANTASY XIV - A Realm Reborn</code>. Some clients save under <code>game/My Games</code>. Rename the copy to <code>FFXIV_CHARA_xx.dat</code> using an unused two-digit number from 01 to 40, then load it in character creation. Avoid overwriting an existing DAT. Aesthetician-only hairstyles or face paint may revert to defaults when the game loads the file. DAT presets carry appearance only.</p>

<a name="equipment"></a><h2>Trying On Gear</h2>
<p>Drag the dividers between the three main panels to resize them. Widen the left panel to see more columns of gear icons. The app remembers your widths. Double-click either divider to reset them.</p>
<p>Choose <b>Armor</b>, <b>Accessories</b>, or <b>Weapons</b>, then a slot. Click an item to try it on. Click a model group to try on its first matching item after the double-click interval, or double-click to browse its variants. Hover over an item for a larger icon and its details. Right-click for details, tags, matching gear, or the FFXIV Wiki link.</p>
<p>Use the eye button on a gear card to remove a piece temporarily or restore it with its dyes. Click the card to locate the worn item. Use <b>×</b> to remove one item or <b>Clear</b> to empty the current outfit. Enter a page number and press <b>Enter</b> to jump.</p>
<p>Undo try-on and dye changes with <b>Ctrl+Z</b>. Redo with <b>Ctrl+Y</b> or <b>Ctrl+Shift+Z</b>. Applying a full outfit is one step. Use <b>Manually Adjust Visor</b> with compatible headgear. On a Viera wearing headgear that supports ear visibility, open <b>Headgear Settings</b> and check or uncheck <b>Show Viera Ears</b>.</p>
<p>Choose <b>Armor → Facewear</b> to browse facewear. Color variants are grouped by style. Double-click a style to see its colors.</p>

<a name="weapons"></a><h2>Weapon Preview</h2>
<p>Choose the <b>Main Hand</b> or <b>Off Hand</b> slot and filter by weapon type. Equip a weapon to select a drawn stance in the Fitting Room. <b>Weapon Preview</b> shows the weapon by itself and lets you switch between <b>Sheathed</b> and <b>Drawn</b>. Use the effects toggle and playback controls to inspect supported weapon effects. Weapon attachment visibility can also be adjusted.</p>

<a name="monsters"></a><h2>Monster Preview</h2>
<p>Choose <b>Monster Preview</b> in the top-left of the preview. Search by name, model number, or duty. The duty filter lists expansions from oldest to newest. Click an entry to preview it or double-click a group to open its model variants. You can filter for bosses or favorites.</p>
<p>Use <b>Play Idle</b> and <b>Pause Idle</b> above the preview to control the idle animation. <b>Show Monster Effects</b> toggles persistent body effects. If your resource pack is missing the model or its materials, switch to a full game installation in Settings.</p>

<a name="pets"></a><h2>Pet Preview</h2>
<p>Choose <b>Pet Preview</b> in the top-left of the preview. Search, filter, or favorite pets. Expand a model group to see its variants.</p>
<p>Choose <b>Summons</b> to preview egis, Demi-Bahamut, Demi-Phoenix, Solar Bahamut and other summon appearances.</p>
<p>Use <b>Play Idle</b> and <b>Pause Idle</b> in the top-right of the preview. Pets with extra idle motions occasionally play them between idle loops.</p>
<p>Pets that can perch show a <b>Perch on Character</b> checkbox in the top-right of the preview. The pet holds a still pose on your character’s shoulder or on a Lalafell’s head. Clear the checkbox to preview the pet on its own.</p>

<a name="search"></a><h2>Search and Favorites</h2>
<p>Search by item name, ID, or tag. Space-separated terms must all match. Use <code>#tag</code> or <code>tag:name</code> to search tags explicitly. Equip Level filters by the required character level. Zero means any level.</p>
<p>Right-click an item for details, copy its name, or edit its tags. Separate tags with commas. Tags and favorites are stored for individual variants. <b>Favorites</b> opens the saved items for the current slot. <b>Reset</b> clears gear filters.</p>

<a name="sets"></a><h2>Matching Gear</h2>
<p>Right-click an individual item to see matching pieces. In the matching gear window, click an item to select it, then choose <b>Try On Selected</b>. Use <b>Try On This Set</b> to apply all included slots and keep the remaining gear. Review possible matches before applying them. If several candidates share a slot, try them individually.</p>

<a name="dyes"></a><h2>Dyeing Gear</h2>
<p>Choose <b>Dye 1</b> or <b>Dye 2</b> on the gear card. The picker stays open while you preview dyes. Right-click a dye slot to restore <b>Undyed</b>, or use the arrows between the slots to swap the two dyes. Unsupported dye slots are disabled.</p>
<p>Use <b>Custom Order</b> to drag dye swatches. The order is shared across slots, and Undyed stays first. Each gear slot remembers its last two dyes. A piece with fewer dye slots uses only the supported dyes. Applying a glamour plate replaces the stored dye selections with the plate's colors.</p>

<a name="camera"></a><h2>Camera and Stance</h2>
<p>Left-drag to orbit, right-drag to pan, and scroll to zoom. The direction buttons switch between front, the character's left side, and back. Rotate 45°, tilt, zoom, or reset with the controls below the preview. <b>Maximize</b> expands the Fitting Room. Press <b>Esc</b> to restore the surrounding panels.</p>
<p>Use the stance selector to preview a game idle stance. <b>Default Stance</b> resets it. In the Fitting Room, <b>Hide character</b> hides the character body while keeping the selected gear. Dragging the camera temporarily holds a playing emote or effect until you release the mouse.</p>
<p>Use the small save icon beneath the character preview to export the current frame as PNG. You can set sampling quality and choose a transparent background. This export uses its own quality settings and the current viewport's pixel dimensions.</p>

<a name="split-preview"></a><h2>Split Preview</h2>
<p>Open the gear icon below the preview and choose <b>Layout</b>. Select two to six viewports to compare characters or outfits. The active viewport receives changes to gear, dyes, and poses. Each viewport renders independently, so higher counts use more memory, CPU, and GPU.</p>
<p>Drag titles to swap viewports and dividers to resize them. Link Cameras shares camera movement. Seamless Viewports removes the titles and gaps. Use the close button on a viewport title, or <b>Close Current Viewport</b> in Layout. Returning to one viewport keeps the active view.</p>
<p>For a custom grid, set row heights and column widths as ratios. Open <b>Merge Cells</b>, select a rectangle spanning rows or columns, and choose <b>Merge Selection</b>. Select a merged cell to split it. Choose <b>Apply Grid</b> to use the layout.</p>

<a name="pose-files"></a><h2>Pose Files</h2>
<p>Choose <b>Pose File</b> from the stance menu. Import one or more <code>.pose</code> files and select a pose to check the skeleton. Use <b>Preview Pose</b> to apply it. Close the library to keep the pose, or use <b>Clear Pose</b> to remove it. Head, eye, and expression settings can be used with a file pose. Switching characters, editing appearance, switching to Weapon Preview, or choosing an emote clears the imported pose from the current view.</p>
<p>The local pose library is saved in <code>用户数据/poses</code>.</p>

<a name="head-eyes"></a><h2>Head and Eyes</h2>
<p>Open <b>Preview Settings → Head and Eyes</b>, or use <b>Head and Eyes</b> in Emotes. <b>Face Camera</b> follows the camera within the character's head range. Press Space to toggle it. <b>Eyes Follow Camera</b> changes gaze. Each eyelid can be set separately, with 0% retaining its current pose and 100% closing that eye.</p>
<p>Pause an emote to modify the head and eyes. Playing or resuming the emote clears these adjustments. Use <b>Restore Defaults</b> to clear them manually.</p>

<a name="emotes"></a><h2>Emotes and imported actions</h2>
<p>In this build, 动作库 opens the motion library. 本地导入 holds local VMD, PAP and POSE entries separately. Use 动作设置 for camera, face, music and foot IK. Full motion exports start at Blender frame 1, corresponding to source frame 0.</p>
<p>Use MOD 衣柜 for clothing and 体型选择 for body packages. In the wardrobe, 当前体型 changes the active body while keeping your outfit. Reimporting an identical package keeps the existing library entry. Local outfits store a snapshot of the selected options. Use 导出 Blender on the lower right to export a still pose, a clip or several actions. In Blender, move the colored hand and foot controls with G. Elbow and knee guides are diamonds.</p>
<p>Open <b>Emotes</b> in the Fitting Room and search by name or ID. Choose an emote, wait for its resources to load, then play. Pause or use the timeline to select a time. You can change playback speed, loop the emote, or use <b>End Emote</b> when an ending is available.</p>
<p>Choose <b>Reset Stance</b> to stop. Supported emotes include their original expressions. You can select a separate facial expression and use <b>Clear Expression</b> to restore the emote's expression. Equip the appropriate main hand weapon for weapon-dependent emotes. Sound is omitted. Missing supported resources and preview limitations are reported in the emote window.</p>

<a name="fashion"></a><h2>Fashion Accessories</h2>
<p>Open <b>Fashion Accessories</b> to browse parasols, wings, and other accessories. Click to equip one. Its actions appear at the top of the window. Play, pause, or seek using the action controls. Choose <b>Change Pose</b> to cycle supported poses, <b>Stop Action</b> to return to idle, or <b>Remove</b> to unequip the accessory.</p>
<p>Ordinary emotes can temporarily hide parasols and handheld accessories. Wings and backpacks can remain visible. If a resource pack lacks an accessory's files, use an updated pack or the game installation.</p>

<a name="mounts"></a><h2>Mounts</h2>
<p>Choose <b>Mounts</b> above the character preview. Search by name or model number and click a mount to ride it. Rotate or zoom the preview while the picker stays open.</p>
<p>Choose an available idle, run, hover, or flight animation. State changes use the available takeoff and landing clips and blend between other motions. Use the playback controls to pause or seek. <b>Show Mount Effects</b> controls mount effects. Mount actions return to the previous riding state when they finish. Choose <b>Remove</b> to dismount.</p>

<a name="studio"></a><h2>Studio Lighting</h2>
<p>Open <b>Preview Settings</b> from the gear icon or use <b>Settings → Studio</b>. Choose a background and lighting preset. <b>Advanced Lighting</b> adjusts ambient light, fill light, material gloss, and up to three additional lights. Set a light direction from the camera, or place an additional light at the camera's current position. Restore defaults to reset the lighting. Save the studio settings to use them next time.</p>
<p><b>Character Self-Shadows</b> lets hair and gear cast shadows on the character. In <b>Quality</b>, choose a sampling mode and optional anti-aliasing enhancement. DLAA requires compatible NVIDIA hardware and drivers. Gear effects can be shown or hidden independently of material glow.</p>

<a name="templates"></a><h2>Glamour Plates</h2>
<p>Use <b>Save Plate</b> to name the current gear, dyes, weapons, and facewear. After applying a saved plate, make changes and save them to that plate or save a new copy. Applying a plate uses the current character and camera. Empty slots remove the corresponding gear.</p>
<p>In <b>Glamour Plates</b>, search, sort, or organize plates into categories. Move single plates through the context menu, or choose <b>Manage Multiple</b> to move a selection. Deleting a category moves its plates to Uncategorized. Batch export and import share multiple plates and their categories; imports add copies.</p>
<p><b>Copy Plate Code</b> copies a code for another Glamour Dresser user. Paste it into <b>Import Plate Code</b>. For the Dalamud Glamourer plugin, use <b>Copy Glamourer Code</b> and import from its clipboard action. A Glamourer code keeps the character's appearance. A Glamour Dresser plate code is for this app.</p>

<a name="share-image"></a><h2>Share Images</h2>
<p>Set the pose, camera, and lighting in the Fitting Room. Select a glamour plate and choose <b>Create Share Image</b>. The image uses the current character wearing that plate. The character image defaults to a 9:16 crop. Changing width or height follows the selected ratio. <b>Full View</b> restores the whole frame, and <b>Restore Defaults</b> restores the initial crop.</p>
<p>Choose the sampling mode and theme. The gear list omits empty slots and expands to fit the outfit. The plate code appears near the bottom. Use <b>View Full Size</b> to inspect the result or <b>Save PNG Image</b> to export it.</p>

<a name="components"></a><h2>Components</h2>
<p>In <b>Settings → Components</b>, choose <b>Import Component</b> and select the component ZIP. Enable or disable it from the list. Choose <b>Open</b> for components with their own menu. Uninstall removes the installed component files. To install it again, import the ZIP again.</p>
<p>The Components tab checks for newer registered packages and shows a download link when one is available. Import the newer ZIP to update.</p>

<a name="storage"></a><h2>Storage and Updates</h2>
<p>Back up the <code>用户数据</code> folder when moving the app. It contains character presets, poses, plates, favorites, tags, and settings. Keep <code>resources</code> if you use imported resource packs.</p>
<p>Use <b>Settings → Storage</b> to check disk usage, clear rebuildable caches, or release memory without closing the current preview. Clearing network cache files may cause them to download again.</p>
<p>Use <b>Settings → Updates</b> to check for upstream releases. To keep your custom tools, back up your data and install compatible enhanced builds separately.</p><p>Original author　泠雨@沃仙曦染　　Enhanced edition　天河沙夜@伊修加德</p>
<p>If loading or rendering fails, open <b>Details</b>. When reporting a problem, include the app version, resource source, character race and gender, hairstyle ID, item name and dyes, and the error or a screenshot.</p>
'''
