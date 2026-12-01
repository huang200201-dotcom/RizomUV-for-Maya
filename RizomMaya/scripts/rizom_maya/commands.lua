-- Executed by the installed RizomUV. Lua array positions are 1-based, native IDs are 0-based.
local function task(name, args)
    local r = assert(_G["Zom" .. name], name)(args)
    if type(r) == "table" then
        if r.Error then error(name .. ": " .. tostring(r.Error.Msg or r.Error.Code)) end
        if r.BijectionFailedIslandIDs and #r.BijectionFailedIslandIDs > 0 then
            error(name .. ": 有 " .. #r.BijectionFailedIslandIDs .. " 个 UV 壳无法展开，请补充切缝后重试。")
        end
    end
    return r
end

local function select_ids(prim, ids)
    assert(#ids > 0, "选区为空，请重新选择需要处理的组件。")
    task("Select", {PrimType=prim, WorkingSet="Visible", ResetBefore=true, Select=true,
                    List=true, EdgesAsPolyEdgeIDs=prim=="Edge", IDs=ids})
end

local function mapped(list, indices)
    local out, seen = {}, {}
    for _,i in ipairs(list) do
        local id = assert(indices[i+1], "面角索引不匹配。")
        if not seen[id] then out[#out+1] = id; seen[id] = true end
    end
    return out
end

local function digest(arr)
    local s1, s2 = 1, 0
    local n = #arr
    for i = 1, n do
        s1 = (s1 + arr[i]) % 65521
        s2 = (s2 + s1) % 65521
    end
    return n, s1, s2
end

local function check_digest(expected, arr, label)
    local n, s1, s2 = digest(arr)
    assert(n == expected[1] and s1 == expected[2] and s2 == expected[3],
           "模型拓扑与 Maya 不一致（" .. label .. "）。")
end

local function same_array(a, b)
    if a == nil or b == nil or #a ~= #b then return false end
    for i = 1, #a do
        if a[i] ~= b[i] then return false end
    end
    return true
end

local function save_compact_uv(output, force_topo, state)
    local d = task("Save", {Data={}}).Data
    local coords = assert(d.CoordsUVW, "RizomUV 未返回有效的 UV 坐标。")
    local n_coords = #coords
    local n_uv = math.floor(n_coords / 3)
    local puv = d.PolyUVWIDs
    local psizes = d.PolySizes
    local uv_buf = {}
    local k = 0
    for i = 1, n_coords, 3 do
        local u, v, w = coords[i], coords[i+1], coords[i+2]
        if u ~= u or v ~= v or u == math.huge or u == -math.huge or v == math.huge or v == -math.huge then
            error("RizomUV 输出了无效 UV。")
        end
        if math.abs(w) > 1e-7 then
            error("RizomUV 返回了未展平的面角。请补充切缝后再展开。")
        end
        k = k + 1
        uv_buf[k] = u .. " " .. v
    end
    local need_topo = force_topo or state.puv == nil or state.coords_n ~= n_coords or not same_array(puv, state.puv)
    local f = assert(io.open(output, "wb"))
    f:write("UV1 ", tostring(n_uv), " ", tostring(#psizes), " ", need_topo and "1\n" or "0\n")
    f:write(table.concat(uv_buf, " "))
    if need_topo then
        f:write("\n", table.concat(psizes, " "), "\n", table.concat(puv, " "))
    end
    f:close()
    state.puv = puv
    state.coords_n = n_coords
end

local function weld_with_align(edges, anchor_face, state, task, select_ids)
    -- Align opposite islands onto anchor seam edges before welding, matching RizomUV's
    -- interactive Move & Weld behavior (first-clicked island stays fixed).
    local face_isl = ZomGet("Lib.Mesh.PolyIDToIslandIDs")
    local anchor_isl = anchor_face and face_isl[anchor_face + 1] or nil
    local sizes = state.sizes
    if not sizes then
        sizes = ZomGet("Lib.Mesh.PolygonSizes")
        state.sizes = sizes
    end
    local uncut = state.uncut
    if not uncut then
        uncut = ZomGet("Lib.MeshUncut.PolygonVertIDs")
        state.uncut = uncut
    end
    local offsets, off = {}, 0
    for f = 1, #sizes do
        offsets[f - 1] = off
        off = off + sizes[f]
    end
    local function edge_key(f, k)
        local n = sizes[f + 1]
        local base = offsets[f]
        local a = uncut[base + k + 1]
        local b = uncut[base + ((k + 1) % n) + 1]
        if a < b then return a .. ":" .. b else return b .. ":" .. a end
    end

    -- Collect selected poly-edges grouped by uncut 3D edge.
    local sel_by_key = {}
    local sel_keys = {}
    for i = 1, #edges, 2 do
        local f, k = edges[i], edges[i + 1]
        local key = edge_key(f, k)
        local list = sel_by_key[key]
        if not list then
            list = {}
            sel_by_key[key] = list
            sel_keys[#sel_keys + 1] = key
        end
        list[#list + 1] = {f = f, k = k, isl = face_isl[f + 1]}
    end

    -- Find opposite faces for single-sided UV selections so we know which island moves.
    local need_opp = {}
    local has_single = false
    for _, key in ipairs(sel_keys) do
        if #sel_by_key[key] == 1 then
            need_opp[key] = true
            has_single = true
        end
    end
    local opp_by_key = {}
    if has_single then
        for f = 0, #sizes - 1 do
            local n = sizes[f + 1]
            local base = offsets[f]
            for k = 0, n - 1 do
                local a = uncut[base + k + 1]
                local b = uncut[base + ((k + 1) % n) + 1]
                local key = a < b and (a .. ":" .. b) or (b .. ":" .. a)
                if need_opp[key] then
                    local s = sel_by_key[key][1]
                    if f ~= s.f then
                        opp_by_key[key] = {f = f, k = k, isl = face_isl[f + 1]}
                    end
                end
            end
        end
    end

    -- Build directed adjacency (u_isl -> v_isl) with anchor-side poly-edges and explicit anchor flags.
    local adj = {}
    local pair_edges = {}
    local explicit_anchor = {}
    local involved = {}
    local function add_link(a_isl, b_isl, f, k)
        involved[a_isl] = true
        involved[b_isl] = true
        adj[a_isl] = adj[a_isl] or {}
        adj[a_isl][b_isl] = true
        local pk = a_isl .. ">" .. b_isl
        local pe = pair_edges[pk]
        if not pe then pe = {}; pair_edges[pk] = pe end
        pe[#pe + 1] = f
        pe[#pe + 1] = k
    end

    for _, key in ipairs(sel_keys) do
        local list = sel_by_key[key]
        if #list >= 2 then
            local e1, e2 = list[1], list[2]
            if e1.isl ~= e2.isl then
                add_link(e1.isl, e2.isl, e1.f, e1.k)
                add_link(e2.isl, e1.isl, e2.f, e2.k)
            end
        elseif #list == 1 then
            local e1 = list[1]
            local e2 = opp_by_key[key]
            if e2 and e1.isl ~= e2.isl then
                explicit_anchor[e1.isl] = true
                add_link(e1.isl, e2.isl, e1.f, e1.k)
                add_link(e2.isl, e1.isl, e2.f, e2.k)
            end
        end
    end

    -- Compute island UV areas for deterministic root selection (explicit anchor > largest UV area).
    local area = {}
    local nodes = {}
    for isl in pairs(involved) do
        nodes[#nodes + 1] = isl
        local ok_a, a = pcall(ZomEval, "Lib.Mesh.Islands." .. isl .. ".GetAreaUVW")
        area[isl] = (ok_a and type(a) == "number") and a or 0
    end
    table.sort(nodes, function(a, b)
        local pa = (a == anchor_isl) and 2 or (explicit_anchor[a] and 1 or 0)
        local pb = (b == anchor_isl) and 2 or (explicit_anchor[b] and 1 or 0)
        if pa ~= pb then return pa > pb end
        if math.abs(area[a] - area[b]) > 1e-12 then return area[a] > area[b] end
        return a < b
    end)

    -- Traverse each connected component as a spanning tree so chains stitch cleanly without swapping.
    local visited = {}
    for _, root in ipairs(nodes) do
        if not visited[root] then
            visited[root] = true
            local queue = {root}
            local head = 1
            while head <= #queue do
                local cur = queue[head]
                head = head + 1
                local nbrs = {}
                for nb in pairs(adj[cur] or {}) do
                    if not visited[nb] then nbrs[#nbrs + 1] = nb end
                end
                table.sort(nbrs, function(a, b)
                    if math.abs(area[a] - area[b]) > 1e-12 then return area[a] > area[b] end
                    return a < b
                end)
                for _, nb in ipairs(nbrs) do
                    visited[nb] = true
                    local pe = pair_edges[cur .. ">" .. nb]
                    if pe and #pe > 0 then
                        select_ids("Edge", pe)
                        pcall(task, "Deform", {
                            PrimType="Edge", WorkingSet="Visible",
                            CenterMode="BBox", Geometrical="TransformIslandsByEdgePairs"
                        })
                    end
                    queue[#queue + 1] = nb
                end
            end
        end
    end

    select_ids("Edge", edges)
    task("Weld", {PrimType="Edge", WorkingSet="Visible"})
end

local constraints = {edge_h="EdgeH", edge_v="EdgeV", edge_a="EdgeA", edge_clear="UnConstrainEdge",
                     pin="Pin", unpin="UnPin", unpin_all="UnPin"}
local rotations = {left=90, right=-90, half=180}
local _state = {puv=nil, coords_n=0, groups={}, sizes=nil, uncut=nil}

return function(q, input, output, arrangement)
    local mode = q.mode
    local automatic = mode=="sharp" or mode=="mosaic"
    local from_xyz = automatic or q.seam_reset
    local reuse = q.reuse_mesh == true and not from_xyz and mode ~= "macro"
    if not reuse then
        local file = {Path=input}
        file[from_xyz and "XYZ" or "XYZUVW"] = true
        task("Load", {File=file})
        _state.puv = nil
        _state.coords_n = 0
        _state.groups = {}
        _state.sizes = nil
        _state.uncut = nil
        if q.size_digest then
            local sizes = ZomGet("Lib.Mesh.PolygonSizes")
            local uncut = ZomGet("Lib.MeshUncut.PolygonVertIDs")
            check_digest(q.size_digest, sizes, "polygon sizes")
            check_digest(q.xyz_digest, uncut, "polygon vertex order")
            _state.sizes = sizes
            _state.uncut = uncut
        end
    elseif q.sync_uv_path then
        local fh = assert(io.open(q.sync_uv_path, "rb"))
        local raw = fh:read("*a")
        fh:close()
        local coords = {}
        local idx = 0
        for num in raw:gmatch("%S+") do
            idx = idx + 1
            coords[idx] = tonumber(num)
        end
        task("Load", {Data={CoordsUVW=coords}})
    end
    local native = (#q.corners>0 or #q.pins>0) and ZomGet("Lib.Mesh.PolygonVertIDs") or {}
    local islands = #q.shells>0 and mapped(q.shells, ZomGet("Lib.Mesh.PolyIDToIslandIDs")) or {}
    local verts = mapped(q.corners, native)
    local groups
    if reuse then
        groups = _state.groups
    else
        groups = not from_xyz and not q.auto_options and arrangement.restore_groups(q,task,mapped) or {}
        _state.groups = groups
    end
    local response = "uv"
    local function constrain(prim,ids,how)
        select_ids(prim, ids)
        task("Constrain",{PrimType=prim, WorkingSet="Visible", Mode=how})
    end
    local function solve(action,whole)
        local prim = whole and "Island" or "Vertex"
        if not whole then select_ids(prim,verts) end
        local args = {PrimType=prim, WorkingSet="Visible", Iterations=q.iterations, ProcessSelection=not whole}
        if #q.pins>0 and not from_xyz then args.PinMapName="Pin" end
        task(action,args)
    end
    local function pack(whole, selection)
        local has_groups = next(groups) ~= nil
        local isolated = false
        if whole then
            task("IslandGroups",{Mode="SetMultiTileLayout",GroupPath="RootGroup",TileColumns=q.columns,TileRows=q.rows})
            task("IslandGroups",{Mode="DistributeInTilesEvenly",GroupPath="RootGroup",WorkingSet="Visible",UseIslandLocks=true})
        else
            assert(q.columns==1 and q.rows==1, "局部排布仅支持单个图块，多图块 UDIM 排布请选择整个模型。")
            select_ids("Island",selection or islands)
            if has_groups then
                task("Hide",{PrimType="Island",Isolate=true,UseSelection=true})
                isolated = true
                task("IslandGroups",{Mode="SetMultiTileLayout",GroupPath="RootGroup",TileColumns=1,TileRows=1})
                task("IslandGroups",{Mode="DistributeInTilesEvenly",GroupPath="RootGroup",WorkingSet="Visible",UseIslandLocks=true})
            end
        end
        local ok, err = pcall(task, "Pack", {
            RootGroup="RootGroup", WorkingSet=(whole or isolated) and "Visible" or "Visible&Selected",
            Translate=true, LayoutScalingMode=whole and 2 or 0,
            RecursionDepth=has_groups and 2 or 1,
            MapResolution=q.resolution,
            MarginSize=q.margin/q.resolution, PaddingSize=q.spacing/q.resolution,
        })
        if isolated then
            pcall(task, "Hide", {PrimType="Island", Show=true, UseAll=true})
        end
        if not ok then error(err, 0) end
    end
    if not reuse and not from_xyz then
        for _,kind in ipairs({"EdgeH","EdgeV","EdgeA"}) do
            if q.constraints[kind] then constrain("Edge",q.constraints[kind],kind) end
        end
        if #q.pins>0 then constrain("Vertex",mapped(q.pins,native),"Pin") end
    end
    if constraints[mode] then
        local pin = mode=="pin" or mode=="unpin" or mode=="unpin_all"
        constrain(pin and "Vertex" or "Edge",pin and verts or q.edges,constraints[mode])
        return "marks"
    elseif mode=="sample" or mode=="density" then
        local a3, a2 = 0, 0
        for _,id in ipairs(islands) do
            local path = "Lib.Mesh.Islands." .. id
            local xyz,uv = ZomEval(path..".GetAreaXYZ"), ZomEval(path..".GetAreaUVW")
            assert(xyz>0 and uv>0,"存在面积为零的 UV 壳，无法计算纹素密度。")
            a3,a2 = a3+xyz,a2+uv
            if mode=="density" then
                local ratio = q.density/(q.resolution*math.sqrt(uv/xyz))
                task("Deform",{PrimType="Island",WorkingSet="Visible",IDs={id},CenterMode="BBox",
                               Transform={ratio,0,0, 0,ratio,0, 0,0,1}})
            end
        end
        if mode=="sample" then return string.format("%.14g",q.resolution*math.sqrt(a2/a3)) end
    elseif mode=="pack" then
        pack(q.full)
    elseif mode=="unfold" or mode=="optimize" then
        solve(mode=="unfold" and "Unfold" or "Optimize",q.full)
    elseif mode=="cut" then
        select_ids("Edge",q.edges)
        task("Cut",{PrimType="Edge",WorkingSet="Visible"})
        if q.unfold_after_cut then solve("Unfold",true) end
    elseif mode=="weld" then
        weld_with_align(q.edges, q.weld_anchor_face, _state, task, select_ids)
        if q.unfold_after_cut then solve("Unfold",true) end
    elseif q.auto_options then
        if q.smooth_weights then
            local uv_vertices = ZomGet("Lib.Mesh.PolygonVertIDs")
            local geom_vertices = ZomGet("Lib.MeshUncut.PolygonVertIDs")
            local weights = {}
            for corner,geom in ipairs(geom_vertices) do
                weights[uv_vertices[corner]+1]=q.smooth_weights[geom+1]
            end
            local zero, one, fractional = false, nil, false
            for i,value in ipairs(weights) do
                if value==0 then zero=true elseif value==1 then one=i else fractional=true end
            end
            if not fractional and not one then
                q.auto_options.Smooth=nil
            elseif not fractional and not zero then
                q.auto_options.Smooth.MapName=nil
            else
                -- The 2022 Lua bridge infers an integer vector from a binary mask.
                -- This double rounds to exactly 1 at Maya vertex-color precision.
                if not fractional then weights[one]=1-1e-12 end
                task("Load",{Data={Maps={MayaAutoSmooth={PrimType="Vertex",Size=1,DefaultValue=0,
                                                         MinValue=0,MaxValue=1,Data=weights}}}})
            end
        end
        if not q.full then
            select_ids("Island",islands)
            task("Hide",{PrimType="Island",Isolate=true,UseSelection=true})
        end
        local pick=task("Select",{PrimType="Edge",WorkingSet="Visible",ResetBefore=true,Select=true,
                                  Auto=q.auto_options})
        local selected=ZomGet("Lib.Mesh.SelectedPolyEdgeIDs")
        if mode=="seam_select" then
            if not q.full then task("Hide",{PrimType="Island",Show=true,UseAll=true}) end
            return "edges|"..table.concat(selected,",")
        end
        if #selected>0 then task("Cut",{PrimType="Edge",WorkingSet="Visible"}) end
        local cached=pick and pick.Auto and pick.Auto.UVW
        if cached and cached.UVWs and #cached.UVWs>0 then
            task("Load",{Data={CoordsUVWPartial=cached}})
        else
            local params=q.auto_unfold
            params.PrimType="Island"; params.WorkingSet="Visible"
            if not from_xyz and #q.pins>0 then params.PinMapName="Pin" end
            task("Unfold",params)
        end
        if not q.full then task("Hide",{PrimType="Island",Show=true,UseAll=true}) end
        if mode=="seam_pack" then
            local ids=not q.full and mapped(q.seam_faces,ZomGet("Lib.Mesh.PolyIDToIslandIDs")) or nil
            pack(q.full,ids)
        end
    elseif automatic then
        local pick = mode=="sharp" and {SharpEdges={AngleMin=q.angle}} or
                     {QuasiDevelopable={Developability=0.6,IslandPolyNBMin=1},HandleCutter=true,
                      PipesCutter=true,StretchLimiter={},Quality=0.6}
        task("Select",{PrimType="Edge",WorkingSet="Visible",ResetBefore=true,Select=true,Auto=pick})
        task("Cut",{PrimType="Edge",WorkingSet="Visible"})
        solve("Unfold",true)
        if q.pack_after then pack(true) end
    elseif mode=="macro" then
        assert(loadfile(q.macro))()
        _state.puv = nil
        _state.coords_n = 0
        task("Save",{File={Path=output,UVWProps=false}})
        return response
    elseif mode:match("^topo_") then
        response=arrangement.topo(q,islands,task,select_ids,mapped)
        if response=="nomatch" or mode=="topo_select" then return response end
    elseif q.native then
        arrangement.deform(q,islands,verts,groups,task,select_ids)
    elseif rotations[mode] or mode=="custom" then
        local prim,ids=q.as_islands and "Island" or "Vertex",q.as_islands and islands or verts
        select_ids(prim,ids)
        local angle = math.rad(rotations[mode] or q.rotation)
        local c,s = math.cos(angle),math.sin(angle)
        task("Deform",{PrimType=prim,WorkingSet=prim=="Island" and "Visible&Selected" or "Visible",
                       CenterMode="BBox",Transform={c,-s,0, s,c,0, 0,0,1}})
    else error("未知操作：" .. tostring(mode)) end
    save_compact_uv(output, q.force_topo == true or not reuse, _state)
    return response
end
